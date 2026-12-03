//! Raw QNX kernel calls. **This is the only file in `qnx-ipc` that contains `unsafe`.**
//!
//! Everything here is declared by hand from the QNX SDP 8.0 headers
//! (`sys/neutrino.h`, `sys/dispatch.h`, `sys/siginfo.h`, `time.h`, `pthread.h`).
//! There is no `libc` crate, no `build.rs` and no proc macro, because the Rust
//! toolchain that ships with QNX SDP 8.0 has no host standard library on
//! Windows, so nothing that must run on the host at build time can compile.
//!
//! Each function below is a *safe* wrapper: it takes slices and plain integers,
//! makes exactly one kernel call, and turns `-1` into an `io::Error` carrying
//! the QNX `errno`. Passing a wrong id to any of them is an error the kernel
//! reports, never undefined behaviour. The struct layouts are compared with a
//! qcc-built probe on the target (`corpus/probe/layout_probe.c`).

use std::ffi::CStr;
use std::io;
use std::os::raw::{c_char, c_int, c_long, c_uint, c_void};
use std::ptr;

/// `rcvid_t`: identifies one received message until it is answered.
pub(crate) type RcvId = i64;

/// `struct _msg_info` (the 64-bit `_msg_info64` layout, 64 bytes).
#[repr(C)]
#[derive(Clone, Copy, Default, Debug)]
pub(crate) struct MsgInfo {
    pub nd: u32,
    pub srcnd: u32,
    pub pid: i32,
    pub tid: i32,
    pub chid: i32,
    pub scoid: i32,
    pub coid: i32,
    pub priority: i16,
    pub flags: i16,
    pub msglen: isize,
    pub srcmsglen: isize,
    pub dstmsglen: isize,
    pub type_id: u32,
    reserved: u32,
}

/// `name_attach_t`, as returned by `name_attach()`.
#[repr(C)]
struct NameAttach {
    dpp: *mut c_void,
    chid: c_int,
    mntid: c_int,
    zero: [c_int; 2],
}

/// `struct sigevent` for a `SIGEV_PULSE` notification (32 bytes on 64-bit).
#[repr(C)]
struct SigEvent {
    notify: c_int,
    pad0: c_int,
    coid: c_int,
    pad1: c_int,
    value: i64,
    code: i16,
    priority: i16,
    pad2: u32,
}

#[repr(C)]
struct Timespec {
    sec: i64,
    nsec: c_long,
}

#[repr(C)]
struct ITimerSpec {
    value: Timespec,
    interval: Timespec,
}

/// `struct sched_param`. Only the first two fields are read; the tail is
/// oversized on purpose so the kernel can never write past it.
#[repr(C)]
struct SchedParam {
    priority: i32,
    curpriority: i32,
    spare: [u64; 8],
}

pub(crate) const NTO_CHF_UNBLOCK: c_uint = 0x0002;
pub(crate) const NTO_CHF_DISCONNECT: c_uint = 0x0008;
const NTO_SIDE_CHANNEL: c_uint = 0x4000_0000;
const SIGEV_PULSE: c_int = 4;
const SIGEV_PULSE_PRIO_INHERIT: i16 = -1;
const CLOCK_MONOTONIC: c_int = 2;

/// Byte offsets inside `struct _pulse` (24 bytes): `code` is an `int8_t` at 4,
/// `value` a `union sigval` at 8, `scoid` an `int32_t` at 16.
pub(crate) const PULSE_CODE_OFFSET: usize = 4;
pub(crate) const PULSE_VALUE_OFFSET: usize = 8;
pub(crate) const PULSE_SCOID_OFFSET: usize = 16;
pub(crate) const PULSE_SIZE: usize = 24;

extern "C" {
    fn name_attach(dpp: *mut c_void, path: *const c_char, flags: c_uint) -> *mut NameAttach;
    fn name_detach(attach: *mut NameAttach, flags: c_uint) -> c_int;
    fn name_open(name: *const c_char, flags: c_int) -> c_int;
    fn name_close(coid: c_int) -> c_int;
    fn ChannelCreate(flags: c_uint) -> c_int;
    fn ChannelDestroy(chid: c_int) -> c_int;
    fn ConnectAttach(nd: u32, pid: c_int, chid: c_int, index: c_uint, flags: c_int) -> c_int;
    fn ConnectDetach(coid: c_int) -> c_int;
    fn MsgSend(coid: c_int, smsg: *const c_void, sbytes: usize, rmsg: *mut c_void, rbytes: usize) -> c_long;
    fn MsgSendPulse(coid: c_int, priority: c_int, code: c_int, value: c_long) -> c_int;
    fn MsgReceive(chid: c_int, msg: *mut c_void, bytes: usize, info: *mut MsgInfo) -> RcvId;
    fn MsgRead(rcvid: RcvId, msg: *mut c_void, bytes: usize, offset: usize) -> isize;
    fn MsgReply(rcvid: RcvId, status: c_long, msg: *const c_void, bytes: usize) -> c_int;
    fn MsgError(rcvid: RcvId, err: c_int) -> c_int;
    fn timer_create(clock: c_int, event: *const SigEvent, id: *mut c_int) -> c_int;
    fn timer_settime(id: c_int, flags: c_int, value: *const ITimerSpec, old: *mut ITimerSpec) -> c_int;
    fn timer_delete(id: c_int) -> c_int;
    fn pthread_self() -> c_int;
    fn pthread_getschedparam(thread: c_int, policy: *mut c_int, param: *mut SchedParam) -> c_int;
}

fn check(rc: c_int) -> io::Result<c_int> {
    if rc == -1 {
        Err(io::Error::last_os_error())
    } else {
        Ok(rc)
    }
}

/// A name registered with `name_attach()`. Dropping it calls `name_detach()`,
/// which also destroys the channel the library created for it.
#[derive(Debug)]
pub(crate) struct NameHandle(*mut NameAttach);

// SAFETY: the pointer is an opaque handle owned by this value. It is only ever
// handed back to `name_detach`, once, from `Drop`. Nothing reads or writes
// through it after construction, so moving or sharing it across threads is fine.
unsafe impl Send for NameHandle {}
unsafe impl Sync for NameHandle {}

impl Drop for NameHandle {
    fn drop(&mut self) {
        // SAFETY: `self.0` came from a successful `name_attach` and is detached only here.
        unsafe { name_detach(self.0, 0) };
    }
}

/// `name_attach(NULL, name, 0)`: registers `name` and returns the handle and
/// the id of the channel the library created (with the unblock and disconnect
/// flags set, so the kernel sends those pulses).
pub(crate) fn attach_name(name: &CStr) -> io::Result<(NameHandle, i32)> {
    // SAFETY: `name` is NUL-terminated and outlives the call. A null dispatch
    // pointer asks the library to create the channel itself.
    let att = unsafe { name_attach(ptr::null_mut(), name.as_ptr(), 0) };
    if att.is_null() {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: a non-null result points to a valid `name_attach_t` until `name_detach`.
    let chid = unsafe { (*att).chid };
    Ok((NameHandle(att), chid))
}

/// `name_open(name, 0)`: connects to a registered name.
pub(crate) fn open_name(name: &CStr) -> io::Result<i32> {
    // SAFETY: `name` is NUL-terminated and outlives the call.
    check(unsafe { name_open(name.as_ptr(), 0) })
}

pub(crate) fn close_name(coid: i32) {
    // SAFETY: plain integer argument; an invalid id is reported with EBADF.
    unsafe { name_close(coid) };
}

pub(crate) fn channel_create(flags: c_uint) -> io::Result<i32> {
    // SAFETY: plain integer argument.
    check(unsafe { ChannelCreate(flags) })
}

pub(crate) fn channel_destroy(chid: i32) {
    // SAFETY: plain integer argument; an invalid id is reported with EINVAL.
    unsafe { ChannelDestroy(chid) };
}

/// `ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0)`: a connection from this
/// process to one of its own channels (used for timers and in-process tests).
pub(crate) fn connect_attach_local(chid: i32) -> io::Result<i32> {
    // SAFETY: plain integer arguments.
    check(unsafe { ConnectAttach(0, 0, chid, NTO_SIDE_CHANNEL, 0) })
}

pub(crate) fn connect_detach(coid: i32) {
    // SAFETY: plain integer argument; an invalid id is reported with EINVAL.
    unsafe { ConnectDetach(coid) };
}

/// `MsgSend`: blocks until the server replies. Returns the status the server
/// passed to `MsgReply`, with the reply bytes copied into `reply`.
pub(crate) fn msg_send(coid: i32, msg: &[u8], reply: &mut [u8]) -> io::Result<i64> {
    // SAFETY: both pointers come from live slices and are passed with their own lengths.
    let status = unsafe { MsgSend(coid, msg.as_ptr().cast(), msg.len(), reply.as_mut_ptr().cast(), reply.len()) };
    if status == -1 {
        Err(io::Error::last_os_error())
    } else {
        Ok(status as i64)
    }
}

/// `MsgSendPulse` at the calling thread's priority.
pub(crate) fn msg_send_pulse(coid: i32, code: i8, value: i64) -> io::Result<()> {
    // SAFETY: plain integer arguments. Priority -1 means "the caller's priority".
    check(unsafe { MsgSendPulse(coid, -1, code as c_int, value as c_long) }).map(drop)
}

/// `MsgReceive`: blocks for the next message or pulse. A receive id of 0 means
/// a pulse was written into `buf`; `MsgInfo` is only meaningful for messages.
pub(crate) fn msg_receive(chid: i32, buf: &mut [u8]) -> io::Result<(RcvId, MsgInfo)> {
    let mut info = MsgInfo::default();
    // SAFETY: `buf` is valid for writes of `buf.len()` bytes and `info` is a
    // valid `_msg_info` out-parameter for the duration of the call.
    let rcvid = unsafe { MsgReceive(chid, buf.as_mut_ptr().cast(), buf.len(), &mut info) };
    if rcvid == -1 {
        Err(io::Error::last_os_error())
    } else {
        Ok((rcvid, info))
    }
}

/// `MsgRead`: copies more of a received message, starting at `offset`.
pub(crate) fn msg_read(rcvid: RcvId, buf: &mut [u8], offset: usize) -> io::Result<usize> {
    // SAFETY: `buf` is valid for writes of `buf.len()` bytes.
    let n = unsafe { MsgRead(rcvid, buf.as_mut_ptr().cast(), buf.len(), offset) };
    if n == -1 {
        Err(io::Error::last_os_error())
    } else {
        Ok(n as usize)
    }
}

pub(crate) fn msg_reply(rcvid: RcvId, status: i64, data: &[u8]) -> io::Result<()> {
    // SAFETY: `data` is a live slice passed with its own length.
    check(unsafe { MsgReply(rcvid, status as c_long, data.as_ptr().cast(), data.len()) }).map(drop)
}

pub(crate) fn msg_error(rcvid: RcvId, errno: i32) -> io::Result<()> {
    // SAFETY: plain integer arguments.
    check(unsafe { MsgError(rcvid, errno) }).map(drop)
}

/// Creates a `CLOCK_MONOTONIC` timer that sends pulse `(code, value)` over
/// `coid`, first after `first_ns` and then every `period_ns` (0 = one shot).
/// The pulse is delivered at the receiving thread's priority.
pub(crate) fn timer_pulse_create(coid: i32, code: i8, value: i32, first_ns: u64, period_ns: u64) -> io::Result<i32> {
    let event = SigEvent {
        notify: SIGEV_PULSE,
        pad0: 0,
        coid,
        pad1: 0,
        value: value as i64,
        code: code as i16,
        priority: SIGEV_PULSE_PRIO_INHERIT,
        pad2: 0,
    };
    let mut id: c_int = 0;
    // SAFETY: `event` and `id` are valid for the duration of the call.
    check(unsafe { timer_create(CLOCK_MONOTONIC, &event, &mut id) })?;
    let split = |ns: u64| Timespec { sec: (ns / 1_000_000_000) as i64, nsec: (ns % 1_000_000_000) as c_long };
    let spec = ITimerSpec { value: split(first_ns), interval: split(period_ns) };
    // SAFETY: `spec` is valid for the duration of the call; the old value is not requested.
    if let Err(e) = check(unsafe { timer_settime(id, 0, &spec, ptr::null_mut()) }) {
        timer_destroy(id);
        return Err(e);
    }
    Ok(id)
}

pub(crate) fn timer_destroy(id: i32) {
    // SAFETY: plain integer argument; an invalid id is reported with EINVAL.
    unsafe { timer_delete(id) };
}

/// The calling thread's `(assigned priority, current priority)`. The two
/// differ while the thread runs at a priority inherited from a sender.
pub(crate) fn thread_priority() -> io::Result<(i32, i32)> {
    let mut policy: c_int = 0;
    let mut param = SchedParam { priority: 0, curpriority: 0, spare: [0; 8] };
    // SAFETY: both out-parameters are valid, and `param` is at least as large
    // as the kernel's `struct sched_param`.
    let rc = unsafe { pthread_getschedparam(pthread_self(), &mut policy, &mut param) };
    if rc != 0 {
        return Err(io::Error::from_raw_os_error(rc));
    }
    Ok((param.priority, param.curpriority))
}

/// Size, alignment and field offsets of the structs declared above, in the
/// text format printed by the C layout probe, so the two can be diffed.
pub(crate) fn layout_lines() -> Vec<String> {
    use std::mem::{align_of, offset_of, size_of};
    let mut out = Vec::new();
    out.push(format!("rcvid_t size={}", size_of::<RcvId>()));
    out.push(format!("_msg_info size={} align={}", size_of::<MsgInfo>(), align_of::<MsgInfo>()));
    macro_rules! field {
        ($name:literal, $ty:ty, $f:ident) => {
            out.push(format!("{}.{} offset={}", $name, stringify!($f), offset_of!($ty, $f)));
        };
    }
    field!("_msg_info", MsgInfo, nd);
    field!("_msg_info", MsgInfo, srcnd);
    field!("_msg_info", MsgInfo, pid);
    field!("_msg_info", MsgInfo, tid);
    field!("_msg_info", MsgInfo, chid);
    field!("_msg_info", MsgInfo, scoid);
    field!("_msg_info", MsgInfo, coid);
    field!("_msg_info", MsgInfo, priority);
    field!("_msg_info", MsgInfo, flags);
    field!("_msg_info", MsgInfo, msglen);
    field!("_msg_info", MsgInfo, srcmsglen);
    field!("_msg_info", MsgInfo, dstmsglen);
    field!("_msg_info", MsgInfo, type_id);
    out.push(format!("_pulse size={}", PULSE_SIZE));
    out.push(format!("_pulse.code offset={}", PULSE_CODE_OFFSET));
    out.push(format!("_pulse.value offset={}", PULSE_VALUE_OFFSET));
    out.push(format!("_pulse.scoid offset={}", PULSE_SCOID_OFFSET));
    out.push(format!("sigevent size={}", size_of::<SigEvent>()));
    out.push(format!("sigevent.sigev_notify offset={}", offset_of!(SigEvent, notify)));
    out.push(format!("sigevent.sigev_coid offset={}", offset_of!(SigEvent, coid)));
    out.push(format!("sigevent.sigev_value offset={}", offset_of!(SigEvent, value)));
    out.push(format!("sigevent.sigev_code offset={}", offset_of!(SigEvent, code)));
    out.push(format!("sigevent.sigev_priority offset={}", offset_of!(SigEvent, priority)));
    out.push(format!("name_attach_t.chid offset={}", offset_of!(NameAttach, chid)));
    out.push(format!("itimerspec size={}", size_of::<ITimerSpec>()));
    out
}
