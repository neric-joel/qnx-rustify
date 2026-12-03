# Setting up

What you need before `python -m rustify doctor` has nothing left to fix. The steps were done on a Windows 11 host; the commands on Linux are the same apart from `qnxsdp-env.sh` and the paths.

Example paths below (`D:\qnx800`, `D:\qnxvm`) are the defaults in `rustify.toml`. Use your own, and keep every one of them free of spaces.

## 1. QNX SDP 8.0 and the Rust toolchain

Install QNX SDP 8.0 with QNX Software Center, and add the Rust package from the same place. Then load the environment and look at both compilers:

```
call D:\qnx800\qnxsdp-env.bat
qcc -V
rustc --version --verbose
```

`qcc -V` lists the variants; this project uses `gcc_ntox86_64`. The Rust compiler that comes with the SDP calls the target `x86_64-pc-qnx`:

```
rustc --target x86_64-pc-qnx hello.rs -o hello_rust
```

It links with `qcc` on its own. Guides written for upstream Rust name the target `x86_64-pc-nto-qnx800`; the SDP's compiler does not accept that name. In code, test `cfg(any(target_os = "qnx", target_os = "nto"))` to cover both.

You do not have to load the environment yourself to use the checker. It reads the SDP folder from `rustify.toml` and loads `qnxsdp-env` itself.

## 2. A QNX 8.0 target

Any QNX 8.0 system you can reach with SSH will do. A virtual machine is the quickest way to get one. `mkqnximage` from the SDP builds it; on Windows it drives VirtualBox or VMware.

Make an SSH key pair, then run `mkqnximage` in an empty folder whose path has no spaces:

```
ssh-keygen -t ed25519 -f D:\qnxvm\key\qnxvm_key -N ""
cd /d D:\qnxvm\image
mkqnximage --type=vbox --hostname=qnxdev --ssh-ident=D:/qnxvm/key/qnxvm_key.pub --run=-h
mkqnximage --getip
```

`--run=-h` starts the machine without a window. `--getip` prints the address to put in `rustify.toml`. `mkqnximage --stop` shuts the machine down.

Check the connection (the long option is explained in the next section):

```
ssh -i D:\qnxvm\key\qnxvm_key -o MACs=hmac-sha2-512-etm@openssh.com,hmac-sha2-256-etm@openssh.com,hmac-sha2-256 root@192.168.56.101 uname -a
```

## 3. Two problems that cost time

**Spaces in a path.** The QNX linker fails when the source folder, the build folder or the SDP folder has a space in its path:

```
ld: cannot find "D:\Projects\QNX Hackathon\...\symbols.o": Invalid argument
```

The same file builds as soon as it is moved. `doctor` checks the repository path for this.

**"Corrupted MAC on input" from ssh or scp.** The OpenSSH client that ships with Windows and the SSH server on QNX agree on a `umac` message authentication code that then fails. Naming the codes to use avoids it:

```
-o MACs=hmac-sha2-512-etm@openssh.com,hmac-sha2-256-etm@openssh.com,hmac-sha2-256
```

The checker passes this option on every call. You only need it when you use `ssh` or `scp` by hand.

## 4. Settings

`rustify.toml` in the repository root:

```toml
[sdp]
root = "D:/qnx800"              # holds qnxsdp-env.bat / qnxsdp-env.sh
qcc_variant = "gcc_ntox86_64"
rust_target = "x86_64-pc-qnx"

[target]
host = "192.168.56.101"         # from `mkqnximage --getip`
user = "root"
key = "D:/qnxvm/key/qnxvm_key"  # the private half of the key given to --ssh-ident
dir = "/tmp/rustify"            # scratch folder on the target, removed after each run
```

`RUSTIFY_SDP`, `RUSTIFY_HOST` and `RUSTIFY_KEY` in the environment override the file.

## 5. Check it

```
python -m rustify doctor
```

A healthy setup ends like this:

```
  ok    compile and link     a Rust hello world links for the target
  ok    target               QNX 8.0.0 at 192.168.56.101
  ok    pidin                present
  ok    on                   present
  ok    dumper               running
  ok    run on the target    hello from Rust on QNX
  ok    librcheck            found in the SDP

  16 ok, 3 notes, 0 to fix
```

Notes are things worth knowing that do not stop a run. The three on the development machine were the target-name difference above, that the SDP has no Rust standard library for the Windows host (so crates with build scripts or proc macros cannot be built, which is why `qnx-ipc` has none), and that `cargo.exe` was blocked by a Windows application-control policy. The checker calls `rustc` directly and does not need Cargo.

## What is not in this repository

No QNX SDP headers, libraries or tools, and no binaries built with them. Everything under `build/` and `report/` is produced on your machine and ignored by git. You need your own QNX licence to build and run.
