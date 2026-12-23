# Releasing

<!-- KEEP IN SYNC: this file is the same in pipecat-ai/pipecat-client-android and in pipecat-ai/pipecat-client-android-transports; apply fixes to both copies. -->

The Pipecat Android client, [pipecat-client-android](https://github.com/pipecat-ai/pipecat-client-android), and its transports, [pipecat-client-android-transports](https://github.com/pipecat-ai/pipecat-client-android-transports), release with [release-please](https://github.com/googleapis/release-please), as Pipecat's iOS and web SDKs do: it keeps a pull request with the next release, and merging it tags the release and uploads it to Maven Central. The transports share one version: `ai.pipecat:daily-transport` and `ai.pipecat:small-webrtc-transport` always release together.

## In short

1. Commits follow [Conventional Commits](https://www.conventionalcommits.org): `feat:` for a feature, `fix:` for a fix, `chore:`, `docs:`, `test:` and others for the rest.
2. Each pull request that changes what apps see adds a line under `# Unreleased` in `CHANGELOG.md`.
3. release-please keeps a pull request titled "chore: release <version>" open, with the next version.
4. Merging it tags the version, publishes its GitHub release, with its changelog entry as the notes, and uploads it to Maven Central.
5. In the transports, a new client on Maven Central opens a pull request moving them to it. Merging that brings the client into the transports' release.

## Recording a change

**The commit** says what kind of change it is, which decides the next version:

| Commit | Example | Release |
|---|---|---|
| `feat:` | `feat: add sendDTMF` | minor: 1.4.0 → 1.5.0 |
| `fix:`, `perf:` | `fix: crash while connecting` | patch: 1.4.0 → 1.4.1 |
| `feat!:`, or a `BREAKING CHANGE:` footer | `feat!: remove onUserTranscript` | major: 1.4.0 → 2.0.0 |
| `chore:`, `docs:`, `test:`, `refactor:`, `ci:`, `build:`, `style:` | `docs: explain sendFile` | none by itself |

A pull request needs at least one Conventional Commit, which CI checks. Merge pull requests, the release ones too, with **Rebase and merge**: `main` requires a linear history, which rules out merge commits, and release-please reads each commit on `main`, which squashing would replace with one titled after the pull request, a title CI doesn't check.

**The changelog** says what changed, for app developers. Add a line to the `# Unreleased` entry at the top of `CHANGELOG.md`, under the section it belongs to, creating the entry or the section when missing:

```markdown
# Unreleased

### Added

- Added `sendDTMF()`, which sends DTMF keypresses such as `"123#"`.

### Fixed

- Fixed a crash while connecting.
```

The sections are `### Added`, `### Changed`, `### Deprecated`, `### Removed` and `### Fixed`, in that order. A breaking change is marked ⚠️ and says what an app changes. In the transports, a line about only one of them names it.

CI fails a pull request that changes a module's `src/main/` without changing `CHANGELOG.md`. When a change isn't one apps see, such as a refactor, add the `no-changelog` label to the pull request instead.

## The release pull request

On each push to `main`, the **Release Please** workflow opens or updates the release pull request, from the `release-please--branches--main--components--<repository>` branch, labeled `autorelease: pending`:

- release-please chooses the version from the commits since the last release, and sets it in `.release-please-manifest.json`, `version.txt`, each module's `libraryVersion` in `build.gradle.kts`, marked `x-release-please-version`, and the README's dependencies, between its `x-release-please` comments.
- Its curate job then dates the `# Unreleased` entry as `# <version> — <date>`, with `scripts/release.py curate`, and makes that entry the pull request's notes, which the GitHub release publishes. Without an `# Unreleased` entry, the notes release-please generated from the commits become the changelog's entry.

release-please rebuilds the pull request from `main` on each run, so don't change its branch: change `main`, and the pull request follows. When there's nothing to release, there's no release pull request.

### Choosing the version

The commits choose it. To release another version, such as a major one without a breaking change, add a commit to `main` with a `Release-As:` footer:

```bash
git commit --allow-empty -m "chore: release 2.0.0" -m "Release-As: 2.0.0"
```

### CI on it

GitHub doesn't run workflows on a pull request a workflow opened, so the curate job starts **CI** on the release branch itself. Its checks show on the pull request. To run them again, run the CI workflow from the Actions tab on the release branch.

## Before merging a release

Check that CI passed on the release pull request's last commit: it runs the unit tests and builds the release. In the client, its **Transports** job also builds the transports' `main` against the client, which finds a break, such as an abstract member added to `Transport`, while the client can still be fixed. A deliberate break fails it too: then the transports need a change ready for when the client is released.

For a release that changes what the transports do, also connect to a bot with each transport, such as with [pipecat-prebuilt-android](https://github.com/pipecat-ai/pipecat-prebuilt-android).

## Publishing

Merging the release pull request makes release-please, on that push to `main`, tag the pull request's last commit on `main` with the version, such as `1.4.0`, and publish its GitHub release. The workflow's publish job then, from the tag, runs the unit tests, generates the signed Maven repository, and uploads it to the [Central Portal](https://central.sonatype.com/publishing/deployments) with `scripts/release.py publish`.

The portal publishes it once it's validated, and the job waits for that, which can take half an hour. To check an upload in the portal before it's published, set `PUBLISHING_TYPE` in `release-please.yaml` to `USER_MANAGED`: the job then ends once it's validated, and someone with access to the `ai.pipecat` namespace clicks **Publish** there.

**Merging the release pull request is the last step, and a version on Maven Central can't be replaced or removed.** A bad release is fixed by releasing the next version.

## Releasing the transports after the client

The transports' **Follow Client** workflow runs on a schedule. When Maven Central has a client newer than the one `gradle/libs.versions.toml` names, it opens a pull request titled "fix(deps): update ai.pipecat:client to <version>", from a `deps/pipecat-client-android-<version>` branch, which moves the transports to it and adds a line under `# Unreleased`.

The transports keep the client's major and minor version: when the client is ahead of them, the commit has a `Release-As:` footer with the client's version, which their release takes.

| The transports are at | What's merged | Release |
|---|---|---|
| 1.4.0 | A fix | 1.4.1, still on client 1.4.0 |
| 1.4.0 | A feature | 1.5.0 |
| 1.4.1 | Client 1.5.0 | 1.5.0 |
| 1.4.1 | Client 1.5.0 and a fix | 1.5.0, with both |

So releasing the client and its transports is:

1. Merge the client's release pull request.
2. Once Maven Central has it, run the transports' Follow Client workflow from its Actions tab. It also runs by itself, but GitHub can start scheduled runs hours late.
3. Merge its pull request once CI passes. The transports' release pull request then has the new client.
4. Merge the transports' release pull request.

A change only to a transport releases on its own, without the client, the same way as any other change.

## The pieces

The same in both repositories, kept in sync:

| File | Does |
|---|---|
| `.github/workflows/release-please.yaml` | Runs release-please, curates its release pull request's changelog and notes, and publishes a release to Maven Central. |
| `.github/workflows/pull-request.yaml` | On each pull request: a Conventional Commit, and the changelog. |
| `.github/dependabot.yml` | Weekly updates of the actions the workflows use. |
| `scripts/release.py` | The release helpers: `curate`, `check`, `publish`, and the transports' client updates. Run it with `python3 scripts/release.py --help`. |
| `RELEASE.md` | This document. |

And in each repository:

| File | Does |
|---|---|
| `release-please-config.json`, `.release-please-manifest.json`, `version.txt` | release-please's configuration, and the released version. |
| `.github/workflows/follow-client.yaml` | In the transports: the pull request moving them to a new client release. |
| `.github/workflows/ci.yaml` | Builds and tests, with `release.py check`. |

To see what a release would upload, without uploading it, with the `RTVI_GPG_SIGNING_KEY` and `RTVI_GPG_SIGNING_PASSPHRASE` variables set:

```bash
./gradlew publishAllPublicationsToPipecatLocalRepoRepository
python3 scripts/release.py publish <version> --dry-run
```

## Repository settings

1. Under **Settings → General → Pull Requests**, turn on **Allow rebase merging**, and turn off **Allow squash merging**.
2. Under **Settings → Actions → General**, turn on **Allow GitHub Actions to create and approve pull requests**.
3. Under **Settings → Environments**, create `maven-central`, limited to the `main` branch, with the secrets `MAVEN_CENTRAL_USERNAME` and `MAVEN_CENTRAL_PASSWORD`: a user token generated in the Central Portal by an account with access to the `ai.pipecat` namespace.
4. Keep the `RTVI_GPG_SIGNING_KEY` and `RTVI_GPG_SIGNING_PASSPHRASE` secrets, which sign the release.
5. Create the `no-changelog` label. release-please creates its `autorelease:` labels itself.

## When something goes wrong

- **No release pull request:** no commit since the last release is a `feat:`, `fix:` or other type that releases. Add a `Release-As:` commit to release anyway.
- **The release pull request's changelog isn't dated:** the Release Please workflow's curate job failed; its log says why, often `release.py check`. Fix `main`, or run the workflow from the Actions tab.
- **A merged release wasn't tagged:** the Release Please workflow's release-please job failed on the push of the merge; run the workflow from the Actions tab.
- **A tagged release isn't on Maven Central:** look at its deployment in the portal first. If it's still publishing, wait for it, even when the job gave up; if it's waiting there, publish it. If it failed or there's none, drop the failed one and run the Release Please workflow from the Actions tab with the tag, which only publishes. If the tagged code itself is at fault, fix it and release the next version.
- **The transports didn't get a Follow Client pull request:** Maven Central must have the client, and the client's `main` its changelog entry. Run the workflow from the Actions tab to see why.
