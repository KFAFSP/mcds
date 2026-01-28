# MCDS

> TODO: Project documentation.

## Global options

The `mcds` CLI accepts a set of global options that apply to all possible subcommands, but must be specified before any subcommand.

### Diagnostic verbosity (`-v,--verbose` and `-w,--no-warnings`)

During operation, tools may generate diagnostic messages and report them to **STDERR**.
These indicate problems with the command-line arguments, assumptions made by the tool, potential loss of data and unrecoverable errors.
If any *errors* would have been reported, the tool will return with a non-zero exit code.

Additional diagnostic remarks can be enabled using the `-v` option:

```sh
mcds -v command ARGS...
```

Warnings can be suppressed with the global `-w` option that must be set directly after `mcds`:

```sh
mcds -w command ARGS...
```

All tool output can be suppressed with the global `-q` option, which may improve processing speed:

```sh
mcds -q command ARGS...
```

## Logfiles (`mcds logs`)

Minecraft server create logfiles that trace server and gameplay events.
The `mcds logs` utility is capable of ingesting and transforming these logfiles for further processing, e.g., event replaying.
Refer to `mcds logs --help` for usage information beyond the overview provided here.

1. **Ingress**

   Using the provided `INPUT`s, the tool discovers instances and log entries.
   When using directories as inputs, the tool expects to find a Minecraft server instance with a `server.properties` file.
   When using files as inputs, the tool expects to find the logs within them.
   During input, gzip-encoded files are detected and decompressed automatically.

   Consider setting the `--encoding` and `--timezone` options, should the system defaults differ from the server environment in which the logs were created.

   The `--format` option can be used to set a fixed format for the logfile parser.
   If unspecified, the format is inferred on a per-file basis by examining the text found within.
   See [Formats](#formats) for more information.

   Examples:

   ```sh
   # Collect from STDIN (the default, even without '-').
   mcds logs -
   # Collect from the 'instances/Vanilla_25565' instance.
   mcds logs instances/Vanilla_25565
   # Collect from all instances in the 'instances' directory.
   mcds logs instances/*
   # Collect from the 'latest.log' file.
   mcds logs instances/Vanilla_25565/logs/latest.log
   # Collect from the files in the 'logs' directory.
   mcds logs instances/Vanilla_25565/logs/*.log*
   ```

2. **Filtering**

   The discovered logfiles are filtered according to criteria specified on the command line.
   Filters can reference the severity, timestamp or message of the entry, or match against the filename they were found in.

   Note that filter instants are relative to the host system timezone, unless explicitly provided with a UTC offset.

   Examples:

   ```sh
   # Collect logs from summer 2014.
   mcds logs logs/* -A 2014-06-21 -B 2014-09-23
   # Collect errors.
   mcds logs logs/* -L ERROR
   # Collect logs with chat messages.
   mcds logs logs/* -m "\[Server\]|<(?:§.)?[a-zA-Z0-9_]{1,16}(?:§.)?>"
   ```

3. **Egress**

   Except in `--quiet` mode, the tool outputs an accumulative statistic of the found entries and generates diagnostics along the way.
   See the following example:

   ```console
   > mcds logs instances/Vanilla_25565
   ------------------------------ Total ------------------------------
      count: 4697
     oldest: 2013-11-08 18:37:30+01:00
     newest: 2014-02-21 12:50:02+01:00 (104 days later)
   ```

   When `--output` is set to a filename or `-`, the collected entries will be encoded as JSONL and written in UTF-8 encoding.
   The `--gzip` flag can be used to enable compression of this output stream.
   Outputting to `-` in interactive mode (to a terminal) will result in a pretty-printed rendering of the results in text form instead.

### Formats

The format of the logfiles has changed over the years.
The **MCDS** project introduces a new structured logging format with a canonical `jsonl` representation.

- `v1` is the old format:

  ```log
  2026-01-21 22:49:31 [INFO] Hello world
  ```

  It features ISO-8601 timestamps with date and time, relative to the server's local timezone.
  Every entry has an associated severity and a message.
  Some mods and modloaders use the `[System]` notation within the message payload to add structure to the entry.
  However, some server messages also use brackets, and therefore systems can't be recovered unambiguously.

- `v2` is the new format:

  ```log
  [22:49:31] [Server thread/INFO] [FML]: Hello world from Forge!
  ```

  It features day-relative ISO-8601 timestamps, although some (newer) Log4j configurations also have better timestamps.
  Unless a time is found, `python-dateutils` is used to parse these more advanced formats, which may contain the date and even the timezone.
  Otherwise, the time must be inferred from the context: the name of the rolling daily log, or the last-modified timestamp of the file itself.

  In addition to at least one system with the severity, there may be additional systems, unambiguously separated from the message by a `:` colon.

- `json` is **MCDS**'s new structured format (line breaks added for clarity):

  ```json
  {
    "timestamp": "2014-02-21T11:50:02+01:00",
    "level": 400,
    "message": "Stopping the server",
    "systems": ["Server thread"]
  }
  ```

  This format is defined via a `msgspec` model, and its JSON schema can be obtained with:

  ```sh
  mcds logs --schema
  ```
