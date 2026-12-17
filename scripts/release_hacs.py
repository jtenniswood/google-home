"""Publish each main revision as a HACS release with a matching manifest."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

MANIFEST = "custom_components/google_home_bridge/manifest.json"
WORKFLOW = ".github/workflows/hacs-release.yml"
VERSION = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
TAG = re.compile(f"v{VERSION}")
RELEASE_AUTHOR = (
    "-c",
    "user.name=github-actions[bot]",
    "-c",
    "user.email=41898282+github-actions[bot]@users.noreply.github.com",
)


def git(*args, env=None, input_text=None):
    """Run Git and return its standard output."""
    return subprocess.run(
        ("git", *args),
        env=env,
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout.strip()


def manifest_at(revision):
    """Read the integration manifest at a Git revision."""
    return json.loads(git("show", f"{revision}:{MANIFEST}"))


def release_snapshot(source, manifest, version):
    """Stamp the release version without changing the main branch or worktree."""
    if manifest["version"] == version:
        return source

    manifest["version"] = version
    blob = git(
        "hash-object", "-w", "--stdin", input_text=json.dumps(manifest, indent=2) + "\n"
    )
    with TemporaryDirectory() as temp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temp) / "index")}
        git("read-tree", source, env=env)
        git("update-index", "--cacheinfo", f"100644,{blob},{MANIFEST}", env=env)
        tree = git("write-tree", env=env)
    return git(
        *RELEASE_AUTHOR,
        "commit-tree",
        tree,
        "-p",
        source,
        "-m",
        f"Set HACS version {version}",
    )


def publish_release(tag):
    """Publish a tag, or confirm its stable release already exists."""
    result = subprocess.run(
        ("gh", "release", "view", tag, "--json", "isDraft,isPrerelease,url"),
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        release = json.loads(result.stdout)
        if release["isDraft"] or release["isPrerelease"]:
            raise SystemExit(f"{tag} already exists as a draft or prerelease.")
        print(f"{tag} is published at {release['url']}", flush=True)
        return
    if result.stderr.strip() != "release not found":
        raise SystemExit(result.stderr.strip() or f"Could not look up {tag}.")
    subprocess.run(
        (
            "gh",
            "release",
            "create",
            tag,
            "--verify-tag",
            "--generate-notes",
            "--latest",
        ),
        check=True,
    )


def run(publish):
    """Walk unreleased first-parent commits in order, including missed runs."""
    history = git("rev-list", "--reverse", "--first-parent", "HEAD").splitlines()
    tags = [
        (tuple(map(int, match.groups())), tag)
        for tag in git("tag", "--list", "v*").splitlines()
        if (match := TAG.fullmatch(tag))
    ]
    previous = None

    if tags:
        previous, tag = max(tags)
        tagged_commit = git("rev-parse", f"refs/tags/{tag}^{{commit}}")
        subject = git(
            "for-each-ref", "--format=%(contents:subject)", f"refs/tags/{tag}"
        )
        source = (
            subject.removeprefix("HACS source ")
            if subject.startswith("HACS source ")
            else tagged_commit
        )
        if source not in history or manifest_at(tagged_commit)["version"] != tag[1:]:
            raise SystemExit(f"{tag} does not match a versioned snapshot of main.")
        revisions = history[history.index(source) + 1 :]
        if publish:
            publish_release(tag)
    else:
        first = (
            git(
                "log",
                "-1",
                "--first-parent",
                "--diff-filter=A",
                "--format=%H",
                "HEAD",
                "--",
                WORKFLOW,
            )
            or history[-1]
        )
        revisions = history[history.index(first) :]

    for source in revisions:
        manifest = manifest_at(source)
        declared = re.fullmatch(VERSION, manifest["version"])
        if declared is None:
            raise SystemExit(f"Invalid integration version in {source}.")
        version = tuple(map(int, declared.groups()))
        if previous is not None:
            major, minor, patch = previous
            version = max(version, (major, minor, patch + 1))
        tag = "v" + ".".join(map(str, version))
        snapshot = release_snapshot(source, manifest, tag[1:])
        if manifest_at(snapshot)["version"] != tag[1:]:
            raise SystemExit(f"Manifest version does not match {tag}.")
        print(f"{tag} from {source} is ready", flush=True)

        if publish:
            git(
                *RELEASE_AUTHOR,
                "tag",
                "-a",
                tag,
                snapshot,
                "-m",
                f"HACS source {source}",
            )
            subprocess.run(("git", "push", "origin", f"refs/tags/{tag}"), check=True)
            publish_release(tag)
        previous = version


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="Publish to GitHub.")
    run(parser.parse_args().publish)
