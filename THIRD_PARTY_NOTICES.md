# Third-party notices

This project's own code is under the [MIT licence](LICENSE). It is built on the following, each under its own licence.

## Included in the image

| Component | Version | Licence | Source |
|-----------|---------|---------|--------|
| Python (official `python` Docker image, Alpine variant) | 3.15.3 | Python Software Foundation License (PSF-2.0) | https://www.python.org/, https://hub.docker.com/_/python |
| Alpine Linux base system | 3.25 | Various open-source licences (mostly MIT, GPL-2.0, BSD) | https://alpinelinux.org/ |
| websocket-client | 1.9.2 | Apache-2.0 | https://github.com/websocket-client/websocket-client |
| ipmitool (Alpine package) | from Alpine 3.25 | BSD-3-Clause | https://github.com/ipmitool/ipmitool |
| tzdata (Alpine package) | from Alpine 3.25 | Public domain | https://www.iana.org/time-zones |

## Downloaded into the image at build time

Nothing besides the packages above: Python's packages come from PyPI and Alpine's from Alpine's own mirrors, both over HTTPS.

## Used at build time and in CI only (not in the image)

| Component | Licence | Source |
|-----------|---------|--------|
| Official `python` Docker image, Debian variant (CI check jobs) | PSF-2.0 and Debian's licences | https://hub.docker.com/_/python |
| Official `docker` Docker image, `cli` variant (Gitea image jobs) | Apache-2.0 | https://hub.docker.com/_/docker |
| actions/checkout (GitHub release workflow) | MIT | https://github.com/actions/checkout |

## Artwork

The logo (`docs/assets/icon.svg`, `icon.png`) and the blueprint icon (`homeassistant/icon.svg`, `icon.png`, `icon@2x.png`) were made for this project and are under its MIT licence. TrueNAS is a trademark of iXsystems, Inc.; this project is not affiliated with iXsystems.
