//! QNX `errno` values (from `errno.h` in SDP 8.0). Several differ from Linux,
//! for example `ENOTSUP` is 48, `ENOSYS` is 89 and `ETIMEDOUT` is 260.

pub const EOK: i32 = 0;
pub const EPERM: i32 = 1;
pub const ENOENT: i32 = 2;
pub const ESRCH: i32 = 3;
pub const EINTR: i32 = 4;
pub const EIO: i32 = 5;
pub const E2BIG: i32 = 7;
pub const EBADF: i32 = 9;
pub const EAGAIN: i32 = 11;
pub const ENOMEM: i32 = 12;
pub const EFAULT: i32 = 14;
pub const EBUSY: i32 = 16;
pub const EEXIST: i32 = 17;
pub const EINVAL: i32 = 22;
pub const ENOSPC: i32 = 28;
pub const ERANGE: i32 = 34;
pub const ENOTSUP: i32 = 48;
pub const ENOSYS: i32 = 89;
pub const EMSGSIZE: i32 = 240;
pub const ETIMEDOUT: i32 = 260;

/// The symbolic name of a QNX errno, for logs and test transcripts.
pub fn name(errno: i32) -> &'static str {
    match errno {
        EOK => "EOK",
        EPERM => "EPERM",
        ENOENT => "ENOENT",
        ESRCH => "ESRCH",
        EINTR => "EINTR",
        EIO => "EIO",
        E2BIG => "E2BIG",
        EBADF => "EBADF",
        EAGAIN => "EAGAIN",
        ENOMEM => "ENOMEM",
        EFAULT => "EFAULT",
        EBUSY => "EBUSY",
        EEXIST => "EEXIST",
        EINVAL => "EINVAL",
        ENOSPC => "ENOSPC",
        ERANGE => "ERANGE",
        ENOTSUP => "ENOTSUP",
        ENOSYS => "ENOSYS",
        EMSGSIZE => "EMSGSIZE",
        ETIMEDOUT => "ETIMEDOUT",
        _ => "E?",
    }
}
