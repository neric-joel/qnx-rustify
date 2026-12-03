# Converter records

One folder per program that `qnx-rustify convert` has drafted. Nothing here is
read by `qnx-rustify verify`, which never calls a model; these files are the
record of how the ports in `ports/` came to be.

```
fixtures/<program>/
  conversion.json     backend, model, date, drafts, and the SHA-256 of the installed port
  draft-N/prompt.md   exactly what the model was given (system prompt, then user prompt)
  draft-N/reply.md    exactly what it answered
  draft-N/port.rs     the Rust file taken from the reply, with the two header lines added
  draft-N/result.json which gate stopped the draft, or that it passed all three
```

The report labels a port "converter output, unedited" only while the file in
`ports/` still has the SHA-256 written in `conversion.json`. Change one byte
and the label becomes "converter output, edited by hand since".

## How the committed drafts were made

Both ports in this repository are draft 1, unedited.

They were made with the `file` backend: `qnx-rustify convert <program> --backend file`
wrote `prompt.md`, the file was handed to Claude Opus 5.5 running as a Claude
Code agent with the instruction to read only that file and answer it, and the
reply was saved as `reply.md`. The model saw no test case, no other file of the
repository and, for the gateway, not the hand-written reference port that
`ports/gateway/src/main.rs` held until then (it is in the git history).

The `api` and `cli` backends send the same prompt through the Anthropic API or
the local `claude` command. They were not used for these drafts: the machine
they were made on had no API key and no logged-in `claude` command. The `cli`
call was tried and stopped at authentication, and the `api` path has not been
run at all.

The gateway prompt has rules 1 to 8. Rule 9 (C library behaviour) was added
before the kv draft, so its prompt has nine.
