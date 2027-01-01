# SPDX-License-Identifier: GPL-3.0-or-later
# IceTune's image: IceTune itself and the connector runner (compose.yaml starts both). docs/IMAGE.md says what is in it.
ARG ICETUNE_VERSION=0.1.0
ARG ICETUNE_COMMIT=unknown

# The base is fixed by digest, for every architecture at once. Raise it with each release, together with
# the address of Python's licence text below; the isolation test takes its base from this line.
FROM python:3.13.18-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS base

FROM base AS packages
COPY requirements.txt /
RUN pip install --quiet --disable-pip-version-check --no-cache-dir --no-deps --require-hashes --only-binary=:all: \
      --target /packages -r /requirements.txt \
 && rm -rf /packages/bin

FROM base AS assembled
# Nothing is installed in a running container, so apt goes with what only it needs, and pip. So does every program that
# runs as root for others.
RUN dpkg --purge apt libapt-pkg7.0 sqv debian-archive-keyring libhogweed6t64 libnettle8t64 libseccomp2 \
 && rm -rf /etc/apt /var/lib/apt \
 && rm -rf /usr/local/bin/pip* /usr/local/lib/python3.13/ensurepip /usr/local/lib/python3.13/site-packages/* \
 && find / -xdev -type f -perm /6000 -exec chmod a-s {} + \
 && groupadd --gid 10001 icetune \
 && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /data --shell /usr/sbin/nologin icetune \
 && install -d -o 10001 -g 10001 -m 700 /data \
 && install -d -o 10001 -g 10001 -m 755 /extensions \
 && install -d -m 755 /run/icetune /scratch /usr/share/licenses/icetune
COPY --from=packages /packages/ /usr/local/lib/python3.13/site-packages/
COPY src/icetune/ /usr/local/lib/python3.13/site-packages/icetune/
COPY schema/ /usr/local/lib/python3.13/site-packages/icetune/schema/
COPY LICENSE /usr/share/licenses/icetune/
COPY licenses/ /tmp/build/licenses/
# Python's image brings only part of Python's licences; this is the whole text, for exactly this version.
ADD --checksum=sha256:952ac05720d7f1dcb63589b35eb0931b1442eb250230a4ad31198eddf0ad6abc \
    https://raw.githubusercontent.com/python/cpython/v3.13.18/Doc/license.rst /tmp/build/licenses/python-3.13.18.rst
COPY scripts/notices.py /tmp/build/
# Compiled now, because nothing can be written later and every connector's process starts Python anew.
ARG ICETUNE_VERSION ICETUNE_COMMIT
RUN python -I /tmp/build/notices.py /tmp/build/licenses /usr/share/licenses/icetune "$ICETUNE_VERSION" "$ICETUNE_COMMIT" \
 && rm -rf /tmp/build /var/log/* /var/cache/* \
 && python -m compileall -q -j 0 --invalidation-mode unchecked-hash /usr/local/lib/python3.13

# One layer, so that the image really holds only what is left above, which is what the notice describes.
FROM scratch
COPY --from=assembled / /
ENV PATH=/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin \
    LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    SQLITE_TMPDIR=/data
# The last one because SQLite sorts and undoes in files, and the 16 MB of /tmp are too small for a large register.
ARG ICETUNE_VERSION ICETUNE_COMMIT
LABEL org.opencontainers.image.title="IceTune" \
      org.opencontainers.image.version="$ICETUNE_VERSION" \
      org.opencontainers.image.revision="$ICETUNE_COMMIT" \
      org.opencontainers.image.description="Self-hosted audio streaming aggregator" \
      org.opencontainers.image.source="https://github.com/Stealthx3/icetune" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"
USER 10001:10001
EXPOSE 8740 8741
CMD ["python", "-m", "icetune"]
