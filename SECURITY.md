# Security

## Supported versions

| Version | Supported |
| --- | --- |
| 0.9.1 (`main`) | Yes |
| 0.9.0 (`release/0.9.0`) | No. Kept for reference only |

Version 0.9.0 can print the server token in the Arma Reforger server log. If you ran it and shared any log lines, replace your token.

## Reporting a problem

Please do not post details of a security problem in a public issue.

1. Open the repository's **Security** tab and choose **Report a vulnerability**, if that button is available.
2. Otherwise, open an issue that says only that you have a security report and how to reach you on Discord.

Include the version, what an attacker could do, and the steps to reproduce it. Never include a live token.

## Running it safely

- Replace the example token before a real game server connects.
- Put the backend behind HTTPS when the game server is on another machine.
- Keep `.env` and the server's `config.json` out of screenshots, issues and commits.
