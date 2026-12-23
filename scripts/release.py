#!/usr/bin/env python3
#
# Copyright (c) 2026, Daily.
#
# SPDX-License-Identifier: BSD-2-Clause
#
# KEEP IN SYNC: this file is the same in pipecat-ai/pipecat-client-android and in
# pipecat-ai/pipecat-client-android-transports; apply fixes to both copies.
#

"""Release helpers for the Pipecat Android client and its transports, around release-please.

release-please (`.github/workflows/release-please.yaml`) chooses each release's
version from the Conventional Commits since the last one, keeps a release pull
request, and tags the release when it merges. It sets the version in
`.release-please-manifest.json`, `version.txt`, the README and each module's
`build.gradle.kts`. The changelog stays hand-written: changes are listed under
`# Unreleased` as they're made, and `curate` dates that entry on the release
pull request and makes it the release's notes. `publish` then uploads the
tagged version to Maven Central.

The script tells the client from the transports by the client's module, which
only its repository has.

    python3 scripts/release.py curate <version> --body <file> --out <file> [--date <YYYY-MM-DD>]
        On the release pull request's branch: dates the `# Unreleased` entry as
        the version, and writes the pull request's description, read from
        --body, to --out with that entry as its notes, keeping the structure
        release-please reads back when it publishes the release.
    python3 scripts/release.py client-update
        In the transports, prints the newest client version on Maven Central
        when it's newer than the one they depend on; otherwise nothing.
    python3 scripts/release.py update-client <version>
        In the transports, moves the ai.pipecat:client dependency to a released
        client version: gradle/libs.versions.toml, and a line under
        `# Unreleased`.
    python3 scripts/release.py release-as <client version>
        In the transports, prints the client version when it's newer than the
        transports', the version a release with it takes; otherwise nothing.
    python3 scripts/release.py check
        Fails when the version differs between the changelog's newest release,
        the manifest, version.txt, the README and the modules.
    python3 scripts/release.py name
        Prints the repository's name.
    python3 scripts/release.py published <version>
        Prints `true` when Maven Central has the version of every artifact of
        this repository, otherwise `false`.
    python3 scripts/release.py publish <version> [--repo <directory>] [--type USER_MANAGED|AUTOMATIC] [--dry-run]
        Uploads the signed Maven repository that Gradle's
        publishAllPublicationsToPipecatLocalRepoRepository generated to the
        Central Portal, and waits until it's validated (USER_MANAGED: someone
        then publishes it in the portal) or published (AUTOMATIC). It reads the
        portal's user token from MAVEN_CENTRAL_USERNAME and
        MAVEN_CENTRAL_PASSWORD. --dry-run only checks and lists the bundle.

It needs no dependencies, and runs on macOS's own Python, 3.9.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = ROOT / "CHANGELOG.md"
README = ROOT / "README.md"
VERSIONS = ROOT / "gradle" / "libs.versions.toml"
MANIFEST = ROOT / ".release-please-manifest.json"
VERSION_TXT = ROOT / "version.txt"
CLIENT_MODULE = ROOT / "pipecat-client-android" / "build.gradle.kts"
CLIENT_REPOSITORY = "https://github.com/pipecat-ai/pipecat-client-android"
GROUP_PATH = "ai/pipecat"
MAVEN_CENTRAL = "https://repo1.maven.org/maven2"
PORTAL = "https://central.sonatype.com/api/v1/publisher"
# How long to wait for the portal, which can take a while to publish, and how often to ask it.
PORTAL_TIMEOUT = 45 * 60
PORTAL_INTERVAL = 15
SECTIONS = ["Added", "Changed", "Deprecated", "Removed", "Fixed"]

VERSION = r"\d+\.\d+\.\d+"
# A changelog entry's heading: `# Unreleased`, or `# 1.4.0 — 2026-12-22`.
ENTRY = re.compile(rf"^# (Unreleased|({VERSION}) [—-] (\d{{4}}-\d{{2}}-\d{{2}}))[ \t]*$", re.MULTILINE)


class ReleaseError(Exception):
    pass


def is_client() -> bool:
    return CLIENT_MODULE.exists()


def parse(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def name() -> str:
    return "pipecat-client-android" if is_client() else "pipecat-client-android-transports"


def modules() -> dict[str, str]:
    """The version of each artifact this repository publishes, from its module's build.gradle.kts."""
    found = {}
    for path in sorted(ROOT.glob("*/build.gradle.kts")):
        text = path.read_text()
        artifact = re.search(r'^\s*artifactId = "([^"]+)"', text, re.MULTILINE)
        if not artifact:
            continue
        version = re.search(rf'^val libraryVersion = "({VERSION})" // x-release-please-version$', text, re.MULTILINE)
        if not version:
            raise ReleaseError(f"{path.relative_to(ROOT)} has no `val libraryVersion` marked x-release-please-version")
        found[artifact.group(1)] = version.group(1)
    if not found:
        raise ReleaseError("No module publishes an artifact")
    return found


def manifest_version() -> str:
    try:
        return json.loads(MANIFEST.read_text())["."]
    except (OSError, ValueError, KeyError) as error:
        raise ReleaseError(f"{MANIFEST.name} has no version for `.`: {error}") from error


def entries(text: str) -> list[tuple[str | None, int, int]]:
    """The changelog's entries, newest first: each one's version (None when unreleased), start and end."""
    matches = list(ENTRY.finditer(text))
    return [
        (match.group(2), match.start(), matches[index + 1].start() if index + 1 < len(matches) else len(text))
        for index, match in enumerate(matches)
    ]


def entry_body(text: str, start: int, end: int) -> str:
    entry = text[start:end]
    return entry.split("\n", 1)[1] if "\n" in entry else ""


def released_version() -> str:
    for version, _, _ in entries(CHANGELOG.read_text()):
        if version:
            return version
    raise ReleaseError("CHANGELOG.md has no released entry")


def required_client() -> str:
    match = re.search(rf'^pipecatClient = "({VERSION})"', VERSIONS.read_text(), re.MULTILINE)
    if not match:
        raise ReleaseError(f"{VERSIONS.relative_to(ROOT)} has no pipecatClient version")
    return match.group(1)


def client_update() -> str | None:
    """The newest client on Maven Central, when it's newer than the one the transports depend on.

    It reads Maven Central rather than the client's tags: a version is tagged
    before it's published, and the transports can't build until it is.
    """
    if is_client():
        raise ReleaseError("client-update is for the transports")
    url = f"{MAVEN_CENTRAL}/{GROUP_PATH}/client/maven-metadata.xml"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            metadata = response.read().decode()
    except OSError as error:
        raise ReleaseError(f"Couldn't read {url}: {error}") from error
    released = re.findall(rf"<version>({VERSION})</version>", metadata)
    if not released:
        raise ReleaseError(f"{url} lists no versions")
    newest = max(released, key=parse)
    return newest if parse(newest) > parse(required_client()) else None


def release_as(client: str) -> str | None:
    """The version the transports' release with a client takes when the client is ahead: the client's own."""
    if is_client():
        raise ReleaseError("release-as is for the transports")
    return client if parse(client) > parse(manifest_version()) else None


def notes(version: str) -> str:
    text = CHANGELOG.read_text()
    for entry_version, start, end in entries(text):
        if entry_version == version:
            return entry_body(text, start, end).strip() + "\n"
    raise ReleaseError(f"CHANGELOG.md has no {version} entry")


def anchor(heading: str) -> str:
    """GitHub's anchor of a Markdown heading."""
    slug = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return slug.replace(" ", "-")


def client_heading(client: str) -> str | None:
    """The client's changelog heading of a version, such as `1.4.0 — 2026-12-01`, from its main branch."""
    url = CLIENT_REPOSITORY.replace("https://github.com", "https://raw.githubusercontent.com") + "/main/CHANGELOG.md"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            text = response.read().decode()
    except OSError:
        return None
    match = re.search(rf"^# ({re.escape(client)} [—-] \d{{4}}-\d{{2}}-\d{{2}})", text, re.MULTILINE)
    return match.group(1) if match else None


def replace_once(path: Path, pattern: str, replacement: str, what: str):
    text = path.read_text()
    updated, count = re.subn(pattern, replacement, text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise ReleaseError(f"{what} not found in {path.relative_to(ROOT)}")
    path.write_text(updated)


def add_to_section(entry: str, section: str, line: str) -> str:
    """Adds a line to a section of a changelog entry, creating the section in its place when missing."""
    heading = f"### {section}"
    lines = entry.rstrip("\n").split("\n")
    if heading in lines:
        index = lines.index(heading) + 1
        while index < len(lines) and lines[index].strip() == "":
            index += 1
        lines.insert(index, line)
        return "\n".join(lines) + "\n"
    # Before the first section that comes after it, or at the end.
    later = {f"### {name}" for name in SECTIONS[SECTIONS.index(section) + 1 :]}
    position = next((index for index, text in enumerate(lines) if text in later), None)
    if position is None:
        lines += ["", heading, "", line]
    else:
        lines[position:position] = [heading, "", line, ""]
    return "\n".join(lines) + "\n"


def write_entry(text: str, start: int, end: int, entry: str) -> str:
    return text[:start] + entry.rstrip("\n") + "\n\n" + text[end:].lstrip("\n")


def update_client(client: str):
    """Moves the transports' ai.pipecat:client dependency to a released client version."""
    if is_client():
        raise ReleaseError("update-client is for the transports")
    if not re.fullmatch(VERSION, client):
        raise ReleaseError(f"{client} isn't a version such as 1.4.0")
    if parse(client) <= parse(required_client()):
        raise ReleaseError(f"The transports already depend on ai.pipecat:client {required_client()}")
    client_entry = client_heading(client)
    if not client_entry:
        raise ReleaseError(f"pipecat-client-android's CHANGELOG.md on main has no {client} entry: release it first")

    replace_once(VERSIONS, rf'^(pipecatClient = "){VERSION}(")', rf"\g<1>{client}\g<2>", "The pipecatClient version")

    link = f"{CLIENT_REPOSITORY}/blob/main/CHANGELOG.md#{anchor(client_entry)}"
    line = f"- Updated the `ai.pipecat:client` dependency to [{client}]({link})."
    text = CHANGELOG.read_text()
    found = entries(text)
    if found and found[0][0] is None:
        _, start, end = found[0]
        entry = text[start:end]
    else:
        start = end = found[0][1] if found else 0
        entry = "# Unreleased\n"
    CHANGELOG.write_text(write_entry(text, start, end, add_to_section(entry, "Changed", line)))
    print(f"{name()} now depends on ai.pipecat:client {client}")


def curate(version: str, date: str, body: Path, out: Path):
    """Dates the changelog for a release, and makes its entry the release pull request's notes.

    release-please reads a merged release pull request's description back to
    publish the release: the notes are between its first and last `---` lines,
    under the version's heading. The description keeps that structure, with the
    changelog's entry in place of the notes release-please generated.
    """
    if not re.fullmatch(VERSION, version):
        raise ReleaseError(f"{version} isn't a version such as 1.4.0")
    lines = body.read_text().replace("\r\n", "\n").strip().split("\n")
    if "---" not in lines:
        raise ReleaseError("The release pull request's description has no `---` around its notes")
    first = lines.index("---")
    last = len(lines) - 1 - lines[::-1].index("---")
    if last == first:
        last = len(lines)
    generated = lines[first + 1 : last]
    heading_index = next(
        (index for index, line in enumerate(generated) if re.match(rf"^#{{2,3}} \[?{re.escape(version)}\b", line)), None
    )
    if heading_index is None:
        raise ReleaseError(f"The release pull request's notes have no heading for {version}")
    heading = generated[heading_index]

    text = CHANGELOG.read_text()
    found = entries(text)
    dated = f"# {version} — {date}\n"
    if found and found[0][0] is None:
        _, start, end = found[0]
        CHANGELOG.write_text(write_entry(text, start, end, dated + entry_body(text, start, end)))
    elif not any(entry_version == version for entry_version, _, _ in found):
        # Nothing was listed under `# Unreleased`: the notes release-please generated are the entry.
        generated_notes = "\n".join(generated[heading_index + 1 :]).strip()
        start = found[0][1] if found else 0
        CHANGELOG.write_text(write_entry(text, start, start, dated + "\n" + generated_notes + "\n"))

    # A `---` line in the notes would end them early when release-please reads them back.
    entry = re.sub(r"^(\s*)-{3,}\s*$", lambda match: match.group(1) + "\\---", notes(version), flags=re.MULTILINE)
    header = "\n".join(lines[:first]).strip()
    footer = "\n".join(lines[last + 1 :]).strip()
    out.write_text(f"{header}\n---\n\n\n{heading}\n\n{entry.strip()}\n\n---\n{footer}\n")
    print(f"Curated {name()} {version}")


def is_published(artifact: str, version: str) -> bool:
    url = f"{MAVEN_CENTRAL}/{GROUP_PATH}/{artifact}/{version}/{artifact}-{version}.pom"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30):
            return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise ReleaseError(f"Couldn't read {url}: {error}") from error
    except OSError as error:
        raise ReleaseError(f"Couldn't read {url}: {error}") from error


def bundle(version: str, repo: Path) -> bytes:
    """The zip the Central Portal takes, of this version of every artifact, which must be signed."""
    archive = BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
        for artifact, module_version in modules().items():
            if module_version != version:
                raise ReleaseError(f"{artifact} is at {module_version}, not {version}")
            directory = repo / GROUP_PATH / artifact / version
            # Only the version's own files: the portal keeps maven-metadata.xml itself.
            files = sorted(path for path in directory.glob(f"{artifact}-{version}*") if path.is_file())
            names = {path.name for path in files}
            for suffix in (".pom", ".aar", "-sources.jar"):
                if f"{artifact}-{version}{suffix}" not in names:
                    raise ReleaseError(f"{directory} has no {artifact}-{version}{suffix}: generate it with Gradle")
            for path in files:
                if path.suffix in (".pom", ".aar", ".module", ".jar"):
                    if f"{path.name}.asc" not in names:
                        raise ReleaseError(f"{path.name} isn't signed: set the RTVI_GPG_* variables for Gradle")
                output.write(path, path.relative_to(repo).as_posix())
    return archive.getvalue()


def portal(path: str, body: bytes = b"", content_type: str | None = None) -> str:
    username, password = os.environ.get("MAVEN_CENTRAL_USERNAME"), os.environ.get("MAVEN_CENTRAL_PASSWORD")
    if not username or not password:
        raise ReleaseError("MAVEN_CENTRAL_USERNAME and MAVEN_CENTRAL_PASSWORD, the portal's user token, aren't set")
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    request = urllib.request.Request(f"{PORTAL}/{path}", data=body, method="POST")
    request.add_header("Authorization", f"Bearer {token}")
    if content_type:
        request.add_header("Content-Type", content_type)
    with urllib.request.urlopen(request, timeout=300) as response:
        return response.read().decode()


def publish(version: str, repo: Path, publishing_type: str, dry_run: bool):
    """Uploads a version to Maven Central through the portal, and waits for it to be validated or published."""
    content = bundle(version, repo)
    if dry_run:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            print("\n".join(archive.namelist()))
        return
    published = [artifact for artifact in modules() if is_published(artifact, version)]
    if published:
        raise ReleaseError(f"Maven Central already has {version} of {', '.join(published)}, which can't be replaced")

    boundary = uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="bundle"; filename="{name()}-{version}.zip"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    )
    body = head.encode() + content + f"\r\n--{boundary}--\r\n".encode()
    try:
        deployment = portal(
            f"upload?name={name()}-{version}&publishingType={publishing_type}",
            body,
            f"multipart/form-data; boundary={boundary}",
        ).strip()
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")
        raise ReleaseError(f"The portal refused the upload: {error} {detail}") from error
    except OSError as error:
        raise ReleaseError(f"Couldn't upload to the portal: {error}. See its deployments before retrying") from error
    print(f"Uploaded {name()} {version} as deployment {deployment}", flush=True)

    done = {"PUBLISHED"} if publishing_type == "AUTOMATIC" else {"VALIDATED", "PUBLISHING", "PUBLISHED"}
    deadline = time.monotonic() + PORTAL_TIMEOUT
    state = None
    while time.monotonic() < deadline:
        try:
            status = json.loads(portal(f"status?id={deployment}"))
        except (OSError, ValueError) as error:
            # The upload is done: a failed question is asked again.
            print(f"Couldn't read the deployment's state, trying again: {error}", flush=True)
            time.sleep(PORTAL_INTERVAL)
            continue
        if status.get("deploymentState") != state:
            state = status.get("deploymentState")
            print(f"  {state}", flush=True)
        if state == "FAILED":
            errors = json.dumps(status.get("errors"), indent=2)
            raise ReleaseError(f"The portal rejected deployment {deployment}: {errors}")
        if state in done:
            if state == "VALIDATED":
                print("Publish it at https://central.sonatype.com/publishing/deployments")
            return
        time.sleep(PORTAL_INTERVAL)
    raise ReleaseError(
        f"Deployment {deployment} is still {state}: follow it at https://central.sonatype.com/publishing/deployments"
    )


def check():
    version = released_version()
    problems = []
    if manifest_version() != version:
        problems.append(f"{MANIFEST.name} has {manifest_version()}")
    text_version = VERSION_TXT.read_text().strip() if VERSION_TXT.exists() else "missing"
    if text_version != version:
        problems.append(f"{VERSION_TXT.name} is {text_version}")
    readme = README.read_text()
    for artifact, module_version in modules().items():
        if module_version != version:
            problems.append(f"{artifact}'s libraryVersion is {module_version}")
        dependency = re.search(rf'"ai\.pipecat:{re.escape(artifact)}:({VERSION})"', readme)
        if not dependency or dependency.group(1) != version:
            problems.append(f"README.md's {artifact} is {dependency.group(1) if dependency else 'missing'}")
    if not is_client():
        required_client()
    if problems:
        raise ReleaseError(f"The changelog's newest release is {version}, but " + "; ".join(problems))
    print(f"{name()} {version} is consistent")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    curate_command = commands.add_parser("curate")
    curate_command.add_argument("version")
    curate_command.add_argument("--body", required=True, type=Path)
    curate_command.add_argument("--out", required=True, type=Path)
    curate_command.add_argument("--date", default=datetime.date.today().isoformat())
    commands.add_parser("client-update")
    update_command = commands.add_parser("update-client")
    update_command.add_argument("version")
    release_as_command = commands.add_parser("release-as")
    release_as_command.add_argument("client")
    commands.add_parser("check")
    commands.add_parser("name")
    published_command = commands.add_parser("published")
    published_command.add_argument("version")
    publish_command = commands.add_parser("publish")
    publish_command.add_argument("version")
    publish_command.add_argument("--repo", type=Path, default=ROOT / "build" / "PipecatLocalRepo")
    publish_command.add_argument("--type", choices=["USER_MANAGED", "AUTOMATIC"], default="USER_MANAGED")
    publish_command.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    try:
        if args.command == "curate":
            curate(args.version, args.date, args.body, args.out)
        elif args.command == "client-update":
            print(client_update() or "")
        elif args.command == "update-client":
            update_client(args.version)
        elif args.command == "release-as":
            print(release_as(args.client) or "")
        elif args.command == "check":
            check()
        elif args.command == "name":
            print(name())
        elif args.command == "published":
            print("true" if all(is_published(artifact, args.version) for artifact in modules()) else "false")
        elif args.command == "publish":
            publish(args.version, args.repo, args.type, args.dry_run)
    except ReleaseError as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
