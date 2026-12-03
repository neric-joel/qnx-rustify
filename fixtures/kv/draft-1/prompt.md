<!-- system prompt -->

You port C programs written for the QNX Neutrino RTOS (QNX SDP 8.0) to safe Rust.

You are given one C program with line numbers, the headers it includes and the Rust code it has to be built on. Reply with one complete Rust source file inside a single ```rust code block. Anything outside that block is ignored.

The port is not judged by reading it. It is compiled with the QNX SDP and run on a QNX target next to the C original, with the same unchanged C test client and the same inputs, and the two are compared: every reply, every error number, every line of standard output and both exit codes. You do not see those inputs.

Rules

1. Behaviour is the contract. Same replies, same error numbers, same text on standard output, same exit code, for every request the C program can receive, including malformed ones. Do not fix, extend or tidy up behaviour. Rules 5 and 6 are the only exceptions.

2. Safe Rust only. No `unsafe`, no `extern`, no `#[link]`, no `#![feature]`, no `include!`. The file is compiled by `rustc --edition 2021` without Cargo, so the only crates are `std` and the ones listed under "Crates you may use".

3. All QNX message passing goes through `qnx_ipc`. Take message layouts from the wire structs you are given and do not redefine them. Use `qnx_ipc::errno` constants, never numeric literals: QNX error numbers are not the Linux ones.

4. Mark every line that ports a message-passing or memory-handling site with a trailing comment `// C:<line>`, where <line> is the line of the C program it came from: MsgReceive, MsgReply, MsgError, MsgRead, name_attach, timer_create, each pulse case, malloc, free, strcpy and the like. One marker per site, on the line that does the work. A reviewer uses the markers to read the two programs side by side, so a wrong line number is worse than none.

5. Where the C program can leave a client without an answer (a path with neither MsgReply nor MsgError), do not copy that. Let the ReplyToken go out of scope, which answers the client with EIO, and put the `// C:<line>` marker of that path on a comment that says so.

6. Where the C program has undefined behaviour, such as writing past a fixed buffer, do what an owned Rust value does naturally, and mark the line.

7. Keep it recognisable: the same handler per message type, the same order of checks, names a reviewer can match. No new features, options or output.

8. Print with `println!` exactly what the C program prints with `printf`.

9. The C library is part of the behaviour. The buffer size given to `fgets`, the field widths and whitespace rules of `scanf`, truncation and integer conversion all decide what the program does with unusual input. Input is bytes and need not be valid UTF-8.

<!-- user prompt -->

# Port `corpus/kv/kv.c` to Rust

A stdin-driven store in legacy C: fixed key buffer, strcpy, hand-rolled linked list, manual malloc and free.

## Crates you may use

`std`

## The C program

The number before each `|` is the line number to use in `// C:<line>` markers.

### corpus/kv/kv.c

```c
   1 | /* Tiny key-value store driven by stdin commands. Written the way legacy C often is:
   2 |  * fixed-size key buffer, strcpy, manual malloc/free, hand-rolled linked list.
   3 |  * Latent bug: set() copies the key with strcpy() into a 16-byte field. */
   4 | #include <stdio.h>
   5 | #include <stdlib.h>
   6 | #include <string.h>
   7 | 
   8 | struct node {
   9 |     char key[16];
  10 |     char *val;
  11 |     struct node *next;
  12 | };
  13 | 
  14 | static struct node *head;
  15 | 
  16 | static struct node *find(const char *k)
  17 | {
  18 |     for (struct node *n = head; n; n = n->next)
  19 |         if (strcmp(n->key, k) == 0)
  20 |             return n;
  21 |     return NULL;
  22 | }
  23 | 
  24 | static void set(const char *k, const char *v)
  25 | {
  26 |     struct node *n = find(k);
  27 |     if (!n) {
  28 |         n = malloc(sizeof *n);
  29 |         n->val = NULL;
  30 |         n->next = head;
  31 |         strcpy(n->key, k); /* no bounds check */
  32 |         head = n;
  33 |     }
  34 |     free(n->val);
  35 |     n->val = malloc(strlen(v) + 1);
  36 |     strcpy(n->val, v);
  37 | }
  38 | 
  39 | static void del(const char *k)
  40 | {
  41 |     struct node **pp = &head;
  42 |     while (*pp) {
  43 |         if (strcmp((*pp)->key, k) == 0) {
  44 |             struct node *d = *pp;
  45 |             *pp = d->next;
  46 |             free(d->val);
  47 |             free(d);
  48 |             return;
  49 |         }
  50 |         pp = &(*pp)->next;
  51 |     }
  52 | }
  53 | 
  54 | int main(void)
  55 | {
  56 |     char line[256], cmd[8], k[128], v[128];
  57 |     while (fgets(line, sizeof line, stdin)) {
  58 |         int n = sscanf(line, "%7s %127s %127s", cmd, k, v);
  59 |         if (n >= 3 && strcmp(cmd, "SET") == 0) {
  60 |             set(k, v);
  61 |             printf("OK\n");
  62 |         } else if (n >= 2 && strcmp(cmd, "GET") == 0) {
  63 |             struct node *x = find(k);
  64 |             printf("%s\n", x ? x->val : "(nil)");
  65 |         } else if (n >= 2 && strcmp(cmd, "DEL") == 0) {
  66 |             del(k);
  67 |             printf("OK\n");
  68 |         } else if (n >= 1 && strcmp(cmd, "DUMP") == 0) {
  69 |             for (struct node *x = head; x; x = x->next)
  70 |                 printf("%s=%s\n", x->key, x->val);
  71 |         } else {
  72 |             printf("ERR\n");
  73 |         }
  74 |     }
  75 |     return 0;
  76 | }
```

The program reads standard input to the end and writes to standard output.
