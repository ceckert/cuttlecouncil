# Upgrade to 0.3.0 from an earlier installation

Use this one-time source upgrade on macOS and Linux. Earlier menu updaters copy the files listed by the **old** runtime. They cannot install the new modules that 0.3.0 imports. A failed menu upgrade can roll back to the previous version. Do not retry it or edit the updater to skip its checks.

For a first installation use the [workstation guide](setup.md). Keep provider credentials and job history private. Source builds execute the selected commit's tests and build script on your workstation, so review and trust the code before running it.

## Verify a published release

Use a clean directory and Python 3.12 or newer. Review the official release and full commit on GitHub first. If the release has not been published, wait for it. Set `EXPECTED_SHA` to the full 40-character commit you reviewed. Run the following steps in one shell and stop on any failure.

~~~sh
set -eu
repo=ceckert/cuttlecouncil
tag=v0.3.0
test -n "${EXPECTED_SHA:-}"
test "$(gh api "repos/$repo/releases/tags/$tag" --jq '.draft == false and .prerelease == false')" = true
test "$(gh api "repos/$repo/git/ref/tags/$tag" --jq 'select(.object.type == "commit") | .object.sha')" = "$EXPECTED_SHA"
test "$(gh api "repos/$repo/commits/$EXPECTED_SHA" --jq 'select(.commit.verification.verified == true) | .sha')" = "$EXPECTED_SHA"
git clone --no-checkout "https://github.com/$repo.git" council-upgrade
cd council-upgrade
test "$(git rev-parse "refs/tags/$tag")" = "$EXPECTED_SHA"
git merge-base --is-ancestor "$EXPECTED_SHA" origin/main
git checkout --detach "$EXPECTED_SHA"
python3 -IB -m unittest discover
test "$(python3 -IB supervisor.py version)" = 0.3.0
if [ "$(uname -s)" = Darwin ]; then
    sh macos/build.sh
    codesign --verify --strict build/CuttleCouncil.app
fi
~~~

## Replace the installed pair

Record the current version and whether the service is paused. Wait for active reviews to finish and quit the menu app. The private backup below includes job history and settings. Keep enough free space for the copy and protect it like the original.

~~~sh
umask 077
cuttlecouncil status
cuttlecouncil pause
state="$HOME/.local/share/pr-supervisor"
backup="$(mktemp -d "$HOME/.local/share/council-before-030.XXXXXXXX")"
echo "$backup"
cp -Rp "$state" "$backup/runtime"
cp -p "$HOME/.local/bin/cuttlecouncil" "$backup/launcher"
python3 -IB supervisor.py setup
test "$(cuttlecouncil version)" = 0.3.0
cuttlecouncil snapshot >/dev/null
cuttlecouncil classifier
if [ "$(uname -s)" = Darwin ]; then
    app="$HOME/Applications/CuttleCouncil.app"
    mkdir -p "$HOME/Applications"
    if [ -d "$app" ]; then mv "$app" "$backup/"; fi
    ditto build/CuttleCouncil.app "$app"
    codesign --verify --strict "$app"
    open "$app"
fi
~~~

Setup reuses the existing repositories, queue and settings. The timer still uses the same launcher. Check the app version in About, then run `cuttlecouncil resume` only if the timer should run. Confirm fresh polls with `cuttlecouncil status`. For current builds see [planner status and controls](shadow.md). Older releases used a separate shadow sampler.

If verification fails, leave reviews paused. Quit the app and stop the timer using the [maintenance instructions](setup.md#stop-or-uninstall). Keep the failed runtime and app aside. Restore the saved runtime, launcher and previous app to their original paths, verify the previous version and snapshot, then re-enable the timer as appropriate. Do not replace newer job records with an old backup after reviews have resumed.

## Later releases

The 0.3.0 updater reads the confirmed release's literal `RUNTIME` list. New regular Python modules can join the paired installation. Existing local files outside the old manifest cannot be overwritten. A failed activation restores replaced files and removes modules added during that attempt. Runtime removals or renamed modules require a reviewed manual migration. Release verification, explicit installation, local app verification and the supervisor lock still apply.
