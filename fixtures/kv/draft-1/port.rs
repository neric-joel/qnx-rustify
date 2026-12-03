// Drafted by `qnx-rustify convert kv` (claude-opus-5-5, draft 1) from corpus/kv/kv.c.
// The report says whether this file is still that draft or has been edited since.
//! Port of corpus/kv/kv.c: a tiny key-value store driven by stdin commands.
//! The hand-rolled linked list becomes a Vec<Node> whose element 0 is `head`;
//! new nodes are inserted at the front, so iteration order matches the C list.

use std::io::{self, BufRead, Write};

struct Node {
    key: Vec<u8>,
    val: Vec<u8>,
}

/// isspace() in the "C" locale: space, \t, \n, \v, \f, \r.
fn is_c_space(b: u8) -> bool {
    b == b' ' || (0x09..=0x0d).contains(&b)
}

/// fgets(buf, size, stdin): reads at most size-1 bytes, stopping after a
/// newline. Returns None at end of input with nothing read, or on error.
fn fgets<R: BufRead>(r: &mut R, size: usize) -> Option<Vec<u8>> {
    let limit = size - 1;
    let mut buf = Vec::new();
    while buf.len() < limit {
        let avail = match r.fill_buf() {
            Ok(a) => a,
            Err(ref e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => return None,
        };
        if avail.is_empty() {
            break;
        }
        let room = limit - buf.len();
        let take = avail.len().min(room);
        let (used, done) = match avail[..take].iter().position(|&b| b == b'\n') {
            Some(p) => (p + 1, true),
            None => (take, false),
        };
        buf.extend_from_slice(&avail[..used]);
        r.consume(used);
        if done {
            return Some(buf);
        }
    }
    if buf.is_empty() {
        None
    } else {
        Some(buf)
    }
}

/// One `%<width>s` conversion: skip leading whitespace, then take up to
/// `width` non-whitespace bytes. None means input ran out before a match.
fn scan_s(s: &[u8], pos: &mut usize, width: usize) -> Option<Vec<u8>> {
    while *pos < s.len() && is_c_space(s[*pos]) {
        *pos += 1;
    }
    if *pos >= s.len() {
        return None;
    }
    let start = *pos;
    while *pos < s.len() && *pos - start < width && !is_c_space(s[*pos]) {
        *pos += 1;
    }
    Some(s[start..*pos].to_vec())
}

/// sscanf(line, "%7s %127s %127s", cmd, k, v). Returns -1 (EOF) if the input
/// ends before the first conversion, otherwise the number of fields assigned.
/// Fields that are not assigned keep their previous contents, as in C.
fn sscanf_cmd(line: &[u8], cmd: &mut Vec<u8>, k: &mut Vec<u8>, v: &mut Vec<u8>) -> i32 {
    let mut pos = 0;
    match scan_s(line, &mut pos, 7) {
        Some(w) => *cmd = w,
        None => return -1,
    }
    match scan_s(line, &mut pos, 127) {
        Some(w) => *k = w,
        None => return 1,
    }
    match scan_s(line, &mut pos, 127) {
        Some(w) => *v = w,
        None => return 2,
    }
    3
}

fn find(head: &[Node], k: &[u8]) -> Option<usize> {
    head.iter().position(|n| n.key.as_slice() == k)
}

fn set(head: &mut Vec<Node>, k: &[u8], v: &[u8]) {
    let idx = match find(head, k) {
        Some(i) => i,
        None => {
            let n = Node { // C:28
                key: k.to_vec(), // C:31 strcpy into key[16] overflows for keys of 16+ bytes (UB); the owned Vec holds the whole key
                val: Vec::new(),
            };
            head.insert(0, n);
            0
        }
    };
    let n = &mut head[idx];
    drop(std::mem::take(&mut n.val)); // C:34
    let mut val = Vec::with_capacity(v.len() + 1); // C:35
    val.extend_from_slice(v); // C:36
    n.val = val;
}

fn del(head: &mut Vec<Node>, k: &[u8]) {
    let mut i = 0;
    while i < head.len() {
        if head[i].key.as_slice() == k {
            let d = head.remove(i);
            let Node { key, val } = d;
            drop(val); // C:46
            drop(key); // C:47
            return;
        }
        i += 1;
    }
}

/// printf("%s\n", s) for a byte string that need not be UTF-8.
fn print_bytes_line(parts: &[&[u8]]) {
    let stdout = io::stdout();
    let mut out = stdout.lock();
    for p in parts {
        let _ = out.write_all(p);
    }
    let _ = out.write_all(b"\n");
}

fn main() {
    let stdin = io::stdin();
    let mut input = stdin.lock();
    let mut head: Vec<Node> = Vec::new();
    let mut cmd: Vec<u8> = Vec::new();
    let mut k: Vec<u8> = Vec::new();
    let mut v: Vec<u8> = Vec::new();

    while let Some(raw) = fgets(&mut input, 256) { // C:57
        // sscanf sees a C string: it ends at the first NUL byte.
        let line = match raw.iter().position(|&b| b == 0) {
            Some(p) => &raw[..p],
            None => &raw[..],
        };
        let n = sscanf_cmd(line, &mut cmd, &mut k, &mut v);
        if n >= 3 && cmd.as_slice() == b"SET" {
            set(&mut head, &k, &v);
            println!("OK");
        } else if n >= 2 && cmd.as_slice() == b"GET" {
            match find(&head, &k) {
                Some(i) => print_bytes_line(&[&head[i].val]),
                None => println!("(nil)"),
            }
        } else if n >= 2 && cmd.as_slice() == b"DEL" {
            del(&mut head, &k);
            println!("OK");
        } else if n >= 1 && cmd.as_slice() == b"DUMP" {
            for x in head.iter() {
                print_bytes_line(&[&x.key, b"=", &x.val]);
            }
        } else {
            println!("ERR");
        }
    }
    let _ = io::stdout().flush();
}
