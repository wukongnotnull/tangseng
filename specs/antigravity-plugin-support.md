# Antigravity plugin support

## Goal

Make the existing tangseng skills installable as a native Antigravity plugin while keeping the same skill sources for Codex, Claude Code, ChatGPT, and Antigravity.

## Requirements

- Add an Antigravity plugin manifest that points to the existing root-level `skills/` directory through Antigravity's default component discovery.
- Put the manifest under `.antigravity-plugin/` so it coexists with the repository's Claude Code plugin manifest.
- Document installation from the GitHub repository and from a local checkout, and explain where to view the installed plugin.
- Preserve existing skill files and their names.
- Do not change the project's existing version number.

## Acceptance criteria

- `agy plugin validate .` recognizes the manifest and discovers all skills without errors.
- No discovered skill exceeds Antigravity's skill body limit.
- README installation instructions cover Antigravity CLI installation and the Antigravity App/IDE plugin locations.
- Existing Codex, Claude Code, and ChatGPT installation instructions remain available.

Antigravity Marketplace publication is outside this change; GitHub and local plugin installation are supported without changing the repository's version.
