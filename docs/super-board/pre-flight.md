# Super Board Pre-Flight

- [✓] GitHub Project #22 (`DownStream`) has all 7 columns (`Backlog`, `Ready`, `Building`, `QA`, `Review`, `Blocked`, `Done`) and labels (`qa`, `bug`, `feature`)
- [✓] Antigravity host (`agy`) guards installed in `.agents/hooks.json` and headless permissions applied in `~/.gemini/antigravity-cli/settings.json`
- [✓] Worker skill readiness verified (`python3 .claude/bin/super-board-skills-ready.py --root . --host agy --profile setup`)
- [✓] Verification commands configured (`verify_commands` in `.claude/super-board/configs/downstream.json`)
- [✓] Merge policy approved (`auto` up to 900 lines, pausing on auth/money/destructive schema)
