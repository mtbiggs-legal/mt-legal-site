# Instructions for coding agents (Codex and others)

## First, check which copy you are in

This project exists in two git repositories:

- **The main project** (branch `master`). All work happens here.
- **The deploy copy**, `mt-legal-site/`, pushed to GitHub as `mtbiggs-legal/mt-legal-site`
  and deployed by Render. It is generated from `master` by a sync script.

Run `git remote get-url origin`. If it ends in `mt-legal-site` or `mt-legal-site.git`,
you are in the deploy copy. Stop: do not edit, commit, push, or open a pull request there.
Tell the person you are working for that changes have to be made in the main project.

Why: the sync script makes the deploy copy match `master`. Anything committed only to the
deploy copy is missing from `master`, and the next deploy removes it from the live site.

## Making a change

1. Work in the main project, starting from `master`.
2. Stage specific files. Never `git add -A` or `git add .`: the folder holds private client
   data that must never be committed.
3. Run the tests: `python -m pytest tests -q`
4. Follow `CLAUDE.md` in the main project. It describes the layout and the rules for
   routes, client files, security and marketing copy.

## Deploying

From the main project folder, after the change is on `master`:

- Mac: `scripts/sync_site.sh` to preview, then `scripts/sync_site.sh --apply`
- Windows: `scripts\sync_site.ps1` to preview, then `scripts\sync_site.ps1 -Apply`

Then, inside `mt-legal-site/`, stage only the files the sync listed, commit, and
`git push origin main`. If the push is rejected, someone pushed to the deploy copy directly:
bring those commits into `master` first. Never force-push.

Website copy is attorney advertising. The attorney approves the wording before it goes live.
