# Security policy

## Supported versions

Fixes go into the latest release only. If you're on an older version,
upgrade first and check whether the problem is still there.

## Reporting a vulnerability

Please report it privately through GitHub:
[open a private report](https://github.com/aravpanwar/gharc/security/advisories/new)
(Security tab, then "Report a vulnerability"). Don't open a public issue
for it.

Include the gharc version, the command or code you ran, and what an
attacker could do with it. You should get a reply within 7 days. gharc has
one maintainer, so a fix can take longer, but you'll hear how it's going.

## What's in scope

gharc downloads hourly files from `data.gharchive.org` over HTTPS, parses
them and writes the matching events to the path you give it. Problems in
that path are in scope, for example a crafted archive line that makes gharc
write outside the output file, or a proxy setting that leaks credentials.

Vulnerabilities in a dependency itself (requests, pyarrow, tqdm, orjson,
click) belong with that project. Do tell us if gharc's lower bounds in
`pyproject.toml` still allow a release with a published fix, or if gharc
calls a dependency in a way that exposes one.
