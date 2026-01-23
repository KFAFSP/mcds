# MCDS

> TODO: Project documentation.

## Logfiles (`mcds logs`)

Minecraft server create logfiles that trace server and gameplay events.
The `mcds logs` utility is capable of ingesting and transforming these logfiles for further processing, e.g., event replaying.
Refer to `mcds logs --help` for usage information beyond the overview provided here.

The `mcds logs` utility has 3 stages:

1. **Ingress**

   Using the provided `INPUT`s, the tool discovers instances and log entries.
   When using directories as inputs, the tool expects to find a Minecraft server instance with a `server.properties` file.
   When using files as inputs, the tool expects to find the logs within them.

   In `--recursive` mode, a single directory must be specified, which is then recursively searched for instances.

2. **Filtering**

   The discovered logfiles are filtered according to criteria specified on the command line.
   Filters can reference the severity, timestamp or message of the entry, or match against the filename they were found in.

3. **Egress**

   In normal mode, the tool writes all entries to the `OUTPUT`.

   In `--stats` mode, the tool generates an overview of the found entries, generating any diagnostics along the way, thus acting as a verifier.
   No JSON output is produced, and no files are written.
   See the following example:

   ```text
   > mcds mcds logs instances/Vanilla_25565 --stats
   instance '.':
      count: 4697
     oldest: 2013-11-08 17:37:30+00:00
     newest: 2014-02-21 11:50:02+00:00 (104 days later)

   total:
     4697 entry(s)
     1 instance(s)
   ```

   In `--recursive` mode, each instance's entries will be concatenated into a single `.jsonl` file and written to the output directory.
   To obtain the output file path, the relative path of the instance in the input directory is applied to the output directory.

   For example, given the following input directory `instances`:

   ```text
   instances
    |-my_instance
    |  |-server.log
    |  |-server.properties
    |-foo
       |-my_other_instance
         |-server.log
         |-server.properties
   ```

   The output directory `logs` will be populated as follows, with all subdirectories being created automatically:

   ```text
   logs
    |-my_instance.jsonl
    |-foo
      |-my_other_instance.jsonl
   ```

The tool provides some additional options to control the input:

- `--timezone` for converting local timestamps to UTC.

  This defaults to your system's local timezone, but you should set it to the server's timezone if that is different.

- `--encoding` for decoding the logfile text.

  Unfortunately, logs usually aren't stored in UTF-8 format.
  They seem to be using the system locale, which is likely `iso8859-3` for users of the Latin alphabet, and the arbitrary default for `mcds logs`.
  Note that Minecraft supported Unicode in chat messages since long ago, but the choice of logfile encoding may have led to permanent data loss on those.

- `--format` for controlling the accepted logfile format.

  It is recommended that you leave this option unset, which causes the tool to detect the format automatically.
  See [Formats](#formats) for a description of the formats.

  You do not have to treat `gzip`ped logs differently - the tool automatically detects the magic bytes and decompresses the stream, regardless of source.

During operation, the tool may generate diagnostic messages.
These indicate problems with the command-line arguments, assumptions made by the tool, potential loss of data and unrecoverable errors.
If any errors were reported, the tool will return with a non-zero exit code.
Warnings can be suppressed with the global `-w` option that must be set directly after `mcds`:

```bash
> mcds -w logs 2014-12-01-1.log.gz --stats
```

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

- `json` is **MCDS**'s new structured format:

  ```json
  {
    "timestamp": "2014-02-21T11:50:02Z",
    "level": 4,
    "message": "Stopping the server",
    "systems": ["Server thread"]
  }
  ```

  This format is defined via a `msgspec` model, and its JSON schema can be obtained with:

  ```bash
  > mcds logs --schema
  ```
