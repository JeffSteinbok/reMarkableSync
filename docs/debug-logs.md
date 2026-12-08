# How to Get DEBUG Logs

When filing a bug report, a DEBUG log helps us diagnose the issue quickly. The log captures detailed information about every step reMarkableSync performs.

## Getting a DEBUG Log

Re-run the command that caused the issue with `--log-level DBG`:

```bash
# Examples:
reMarkableSync sync --log-level DBG
reMarkableSync sync --wifi --log-level DBG
reMarkableSync pdf --log-level DBG
```

This does two things:

1. **Prints** detailed debug output to the console
2. **Writes** a full log to the machine-local `remarkablesync.log` file

## Finding the Log File

Logs stay outside your backup and export directories so cloud sync is not blocked by open runtime files:

| Platform | Default Location |
|----------|-----------------|
| macOS app bundle | `~/Library/Application Support/remarkablesync/logs/remarkablesync.log` |
| macOS CLI and portable ZIP | `~/Library/Caches/remarkablesync/logs/remarkablesync.log` |
| Windows  | `%LOCALAPPDATA%\remarkablesync\logs\remarkablesync.log` |
| Linux    | `~/.local/state/remarkablesync/logs/remarkablesync.log` |

On Linux, `XDG_STATE_HOME` overrides `~/.local/state`. The CLI header and the tray's **Open Log File** item point to the current log.

## Attaching to a Bug Report

1. Copy the console output or open the `remarkablesync.log` file.
2. Review the output and redact passwords, API tokens, and any private file paths or notebook names.
3. Paste the redacted excerpt into the **Debug Log** field. For longer logs, attach a redacted copy to the GitHub issue.

## Sensitive Information

Current session headers record the command name and omit all arguments. Older logs, including rotated files such as `remarkablesync.log.1`, may contain passwords or API tokens. Delete logs created by older versions. If you shared an older log, remove the shared copy where possible and change any exposed passwords or revoke and replace exposed tokens.
