# Security Policy

## Supported versions

Only the newest version of the Chromebook Toggle Tool gets security fixes.

| Version | Supported |
| ------- | --------- |
| [Newest release](https://github.com/GuruGabe/Chromebook-Toggle-Tool/releases/latest) | Yes |
| Any older version | No - please update |

How to update: **Help -> Check for updates now** in the app, or see
[Updating](https://github.com/GuruGabe/Chromebook-Toggle-Tool#updating) in the README.

## Reporting a security problem

**Please do not report security problems in a public issue or discussion.**

Report them privately on GitHub:

1. Open [Report a vulnerability](https://github.com/GuruGabe/Chromebook-Toggle-Tool/security/advisories/new)
   (you need a GitHub account), or go to this page's **Security** tab and click
   **Report a vulnerability**.
2. Describe the problem. These help the most:
   - the version of the Chromebook Toggle Tool and how it was installed
     (Setup.exe, zip, macOS app, Linux package)
   - your operating system and the version of GAM
   - the steps that show the problem, and what someone could do with it
3. **Leave out anything private:** passwords, GAM's sign-in files
   (`oauth2.txt`, `oauth2service.json`, `client_secrets.json`), real serial
   numbers, and the names or addresses of real users. Use made-up ones such as
   `pat@example.com`.

Only you and the maintainer can see the report. Answers come in the same place.
When a problem is confirmed, the fix goes into a new release and its release
notes.

## What belongs here

- **The Chromebook Toggle Tool itself:** the app, its installers and its
  updater.
- **Not GAM.** The tool runs [GAM](https://github.com/GAM-team/GAM), which is a
  separate project. Please report security problems in GAM to that project.

Other problems and ideas are welcome as normal
[issues](https://github.com/GuruGabe/Chromebook-Toggle-Tool/issues).

More about using the tool safely:
[Safety notes](https://github.com/GuruGabe/Chromebook-Toggle-Tool#safety-notes-please-read) in the README.
