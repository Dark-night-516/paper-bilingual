# macOS setup and troubleshooting

Use a trusted copy of the full repository. Run these commands from the folder containing `README.md` and `paper-bilingual/`. The installer accepts Python 3.11 to 3.13. Replace `python3.12` with an existing interpreter path if needed. Apple Silicon with Python 3.12 and existing dependencies has been tested. A full setup on a new Mac has not been verified.

## Install and try the sample

```sh
python3.12 -B paper-bilingual/scripts/setup.py --install
BASE="$HOME/.local/share/paper-bilingual"
PY="$BASE/runtime/bin/python"
SKILL="$HOME/.agents/skills/paper-bilingual"
CLI="$SKILL/scripts/paper.py"
"$PY" -B "$CLI" doctor --share
```

The installer downloads packages into a dedicated environment, installs the skill, verifies its files and creates a private configuration and launcher. It will stop if it detects an existing installation. Do not delete an existing skill. Find its actual folder and use the Python recorded in its `runtime.local.json`. Older installs may live under `$CODEX_HOME/skills` or `~/.codex/skills`.

On first use, `model_config_valid` is normally false. The following example does not require a model key. It starts a temporary loopback server, processes synthetic content with preset translations and leaves both PDFs in a new folder. Layout assets may download on first use. Do not expose the server to the network.

```sh
"$PY" -B tests/smoke_automatic.py "$CLI" --demo-dir "$BASE/examples"
```

Look for `demo` set to `passed` and open the returned paths. A successful run checks local processing. It cannot establish model access or translation quality.

## Configure a real provider

The wizard and the generated summary are in Chinese. In Finder, press `⌘⇧G`, enter `~/.local/share/paper-bilingual/` and double-click `Configure.command`. Only the user should operate this wizard in a local Terminal window.

1. Enter the full HTTPS endpoint ending in `/chat/completions`. A base URL ending only in `/v1` will not work. Loopback services may use HTTP.
2. Enter the model ID, not the key. For a local server, enter `y` if authentication is required.
3. Check the destination host and type `yes` to confirm. If authentication is needed, enter the key only at the system password prompt. Characters are hidden. The key goes into macOS Keychain. Never paste it into Codex.

The wizard accepts only an untouched local template. To use environment variables, custom JSON HTTP services or an existing configuration, see [model settings in Chinese](../paper-bilingual/references/models.md). Do not edit the repository template. Do not reuse a provider's credentials with a different host.

Start a new Codex chat. A local credential check can request Keychain access and inspect local Zotero availability without contacting the translation provider. Check the requesting process before granting access. A real probe or translation can incur charges.

## If something goes wrong

- **Access denied**  A private repository requires permission. Do not paste GitHub tokens into chat.
- **Missing dependencies**  Check the first pip error and the Python version. Do not replace system Python.
- **No sample**  Check that the full source includes `tests/`. Verify local loopback access and the layout cache under `~/.cache/babeldoc`.
- **Zotero is unavailable**  Single-paper output and the demo do not require Zotero.
- **Existing version**  From the new source, use the installed Python and the actual destination to compare managed files. A nonzero check may mean the two versions differ.

```sh
"$PY" -B paper-bilingual/scripts/install_skill.py --destination "$SKILL" --check
```

Only after reviewing changes, stopping active jobs and deciding to update, replace `--check` with `--update`. The installer backs up replaced code. Check dependencies separately and repeat the comparison. To disable the skill, move its folder outside the skill search paths and restart Codex. Keep your output, settings and any shared caches until you have reviewed them.
