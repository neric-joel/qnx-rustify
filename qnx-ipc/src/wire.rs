//! Message layouts described once, at their C byte offsets, with no `unsafe`.
//!
//! A C client and a Rust server only interoperate if both agree on every
//! byte of every message. C gets that from a shared header. [`wire_struct!`]
//! is the Rust side of that header: each field is written with the offset the
//! C compiler gave it, and [`Wire::LAYOUT`] lets a probe print those offsets
//! so they can be diffed against `offsetof()` output from qcc on the target.
//!
//! This module has no QNX dependency; its tests run on any host.

/// A fixed-size integer that can be read from and written to message bytes
/// in the machine's native byte order.
pub trait Scalar: Copy {
    const SIZE: usize;
    /// Reads a value from the start of `bytes`. Panics if `bytes` is shorter
    /// than [`SIZE`](Self::SIZE); use [`read`] for a checked version.
    fn get(bytes: &[u8]) -> Self;
    /// Writes the value to the start of `out`.
    fn put(self, out: &mut [u8]);
}

macro_rules! scalar {
    ($($ty:ty),*) => {$(
        impl Scalar for $ty {
            const SIZE: usize = std::mem::size_of::<$ty>();
            fn get(bytes: &[u8]) -> Self {
                let mut raw = [0u8; std::mem::size_of::<$ty>()];
                raw.copy_from_slice(&bytes[..Self::SIZE]);
                <$ty>::from_ne_bytes(raw)
            }
            fn put(self, out: &mut [u8]) {
                out[..Self::SIZE].copy_from_slice(&self.to_ne_bytes());
            }
        }
    )*};
}
scalar!(u8, i8, u16, i16, u32, i32, u64, i64);

/// Reads a scalar at `offset`, or `None` if the message is too short.
pub fn read<T: Scalar>(bytes: &[u8], offset: usize) -> Option<T> {
    let end = offset.checked_add(T::SIZE)?;
    bytes.get(offset..end).map(T::get)
}

/// Writes a scalar at `offset`. Returns `false` if it does not fit.
pub fn write<T: Scalar>(out: &mut [u8], offset: usize, value: T) -> bool {
    match offset.checked_add(T::SIZE).and_then(|end| out.get_mut(offset..end)) {
        Some(slot) => {
            value.put(slot);
            true
        }
        None => false,
    }
}

/// One field of a [`Wire`] type, as a layout probe prints it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Field {
    pub name: &'static str,
    pub offset: usize,
    pub size: usize,
}

/// A message with a fixed layout shared with C.
pub trait Wire: Sized {
    /// The struct's name on the C side.
    const NAME: &'static str;
    /// `sizeof` the C struct, padding included.
    const SIZE: usize;
    /// Every field with its offset and size.
    const LAYOUT: &'static [Field];

    /// Writes the fields at their offsets. `out` must hold [`SIZE`](Self::SIZE) bytes.
    fn encode(&self, out: &mut [u8]);

    /// Reads the fields, or `None` if `bytes` is shorter than [`SIZE`](Self::SIZE).
    fn decode(bytes: &[u8]) -> Option<Self>;

    /// The encoded message, padding bytes zeroed.
    fn to_bytes(&self) -> Vec<u8> {
        let mut out = vec![0u8; Self::SIZE];
        self.encode(&mut out);
        out
    }

    /// The layout in the text format the C probe prints.
    fn layout_lines() -> Vec<String> {
        let mut lines = vec![format!("{} size={}", Self::NAME, Self::SIZE)];
        for f in Self::LAYOUT {
            lines.push(format!("{}.{} offset={} size={}", Self::NAME, f.name, f.offset, f.size));
        }
        lines
    }
}

/// Declares a message struct and implements [`Wire`] for it.
///
/// ```
/// use qnx_ipc::{wire_struct, Wire};
///
/// wire_struct! {
///     /// `struct set_req` from the C header.
///     pub struct SetReq: 12 {
///         0 => msg_type: u16,
///         4 => sensor: u32,
///         8 => value: i32,
///     }
/// }
///
/// let bytes = SetReq { msg_type: 0x201, sensor: 3, value: -40 }.to_bytes();
/// assert_eq!(bytes.len(), 12);
/// assert_eq!(SetReq::decode(&bytes).unwrap().value, -40);
/// ```
///
/// The number after the colon is `sizeof` the C struct; the number before each
/// `=>` is that field's `offsetof`. A field that would not fit inside the
/// struct fails to compile.
#[macro_export]
macro_rules! wire_struct {
    (
        $(#[$meta:meta])*
        $vis:vis struct $name:ident : $size:literal {
            $( $offset:literal => $field:ident : $ty:ty ),+ $(,)?
        }
    ) => {
        $(#[$meta])*
        #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
        $vis struct $name {
            $( pub $field: $ty ),+
        }

        impl $crate::Wire for $name {
            const NAME: &'static str = stringify!($name);
            const SIZE: usize = $size;
            const LAYOUT: &'static [$crate::wire::Field] = &[
                $( $crate::wire::Field {
                    name: stringify!($field),
                    offset: $offset,
                    size: <$ty as $crate::wire::Scalar>::SIZE,
                } ),+
            ];

            fn encode(&self, out: &mut [u8]) {
                $( <$ty as $crate::wire::Scalar>::put(self.$field, &mut out[$offset..]); )+
            }

            fn decode(bytes: &[u8]) -> Option<Self> {
                if bytes.len() < $size {
                    return None;
                }
                Some($name {
                    $( $field: <$ty as $crate::wire::Scalar>::get(&bytes[$offset..]) ),+
                })
            }
        }

        const _: () = {
            $( assert!($offset + <$ty as $crate::wire::Scalar>::SIZE <= $size, "field does not fit in the struct"); )+
        };
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    wire_struct! {
        struct Sample: 16 {
            0 => kind: u16,
            2 => flags: u16,
            4 => sensor: u32,
            8 => value: i64,
        }
    }

    #[test]
    fn fields_land_at_their_offsets() {
        let bytes = Sample { kind: 0x0201, flags: 0, sensor: 7, value: -2 }.to_bytes();
        assert_eq!(bytes.len(), 16);
        assert_eq!(&bytes[0..2], &0x0201u16.to_ne_bytes());
        assert_eq!(&bytes[4..8], &7u32.to_ne_bytes());
        assert_eq!(&bytes[8..16], &(-2i64).to_ne_bytes());
    }

    #[test]
    fn decode_reverses_encode() {
        let msg = Sample { kind: 9, flags: 1, sensor: u32::MAX, value: i64::MIN };
        assert_eq!(Sample::decode(&msg.to_bytes()), Some(msg));
    }

    #[test]
    fn short_message_is_refused() {
        assert_eq!(Sample::decode(&[0u8; 15]), None);
    }

    #[test]
    fn checked_read_and_write_respect_bounds() {
        let mut buf = [0u8; 6];
        assert!(write(&mut buf, 2, 0x1234_5678u32));
        assert_eq!(read::<u32>(&buf, 2), Some(0x1234_5678));
        assert!(!write(&mut buf, 4, 1u32));
        assert_eq!(read::<u32>(&buf, 4), None);
        assert_eq!(read::<u16>(&buf, usize::MAX), None);
    }

    #[test]
    fn layout_lines_match_the_probe_format() {
        let lines = Sample::layout_lines();
        assert_eq!(lines[0], "Sample size=16");
        assert_eq!(lines[3], "Sample.sensor offset=4 size=4");
    }
}
