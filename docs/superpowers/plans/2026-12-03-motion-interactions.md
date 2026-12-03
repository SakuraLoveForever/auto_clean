# AutoClean Motion Interactions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add polished, responsive motion to the existing compact Windows desktop app.

**Architecture:** Keep Tkinter/ttk controls and existing business callbacks. Add a small keyed, cancellable animation driver and targeted UI effects using Tk after, monotonic time, and existing Pillow only.

**Tech Stack:** Python 3.14 / Tk 9.0 installed; stdlib tkinter, ctypes; existing Pillow and pystray.

**Spec:** design-system/autoclean/MASTER.md

## Global Constraints

- Work in existing checkout E:\dev\my_projects\Vibe Coding\auto_clean. No framework migration or new runtime dependency.
- Keep existing uncommitted BoostNet changes in autoclean/ui.py and autoclean/config.py, and leave autoclean/boostnet_cleanup.py and tests/test_boostnet_cleanup.py untouched.
- No real cleanup, registry changes, process termination, publishing or commits during this task. Preview and GUI tests must patch those side effects.
- Source baseline HEAD ba42703810bf2da996031788857cc6a0e58409f1; working tree has the four pre-existing BoostNet files. Baseline: 46 unittest tests pass.
- Use the configured implementer role; independent reviewer is read-only. Maximum three review rounds.

## Review Focus

1. Rapid tab changes must settle on the latest page and correct minimum height without recursive configure loops.
2. A manually enlarged window must remain enlarged; narrower normal layout must not clip controls or navigation.
3. Disabling animations mid-flight must settle state and leave no visual animation jobs.
4. Hidden/minimized/destroyed windows must cancel visual jobs; showing a busy window must resume its indicator without duplicate timers.
5. Mouse, keyboard and disabled buttons must preserve native action semantics and visible focus.

### Task 1: Integrated native desktop motion

**Files:**
- Create: autoclean/motion.py (small driver and directly related native motion helpers).
- Modify: autoclean/ui.py, autoclean/config.py.
- Create: tests/test_motion.py and tests/test_ui_motion.py (unittest; real Tk with mocked application side effects).
- Update README.md for the setting and preview only if useful.
- Evidence: docs/validation/motion-2026-12-03.md and optional preview images.

**Interfaces:**
- Keep AutoCleanApp public actions, clean_notebook, scan_button, clean_button and status_label compatible.
- Preserve _set_busy(bool, str), _fit_clean_tab and all existing cleaner/config callbacks.
- Motion driver supports keyed replacement, cancellation, finishing, and explicit enable/visibility lifecycle. Exact private implementation is delegated.
- Config adds settings.animations_enabled, default True; Windows client-area animation preference also gates effects.

- [ ] Write and run failing tests for interpolation endpoints, keyed replacement/cancellation, disabled/static completion and destruction.
- [ ] Implement the smallest driver, using elapsed time rather than accumulating frame steps.
- [ ] Add real Tk regression tests for all five Review Focus conditions plus five-page layout, empty selection and error status behavior, and busy-to-complete transitions.
- [ ] Integrate animated navigation marker, button hover/press feedback, smooth auto-height, flowing busy indicator and completion emphasis. Keep original cleanup and scheduling logic.
- [ ] Run `python -m unittest discover -s tests -v` and `python -m compileall -q autoclean tests` with zero failures.
- [ ] Inspect actual rendered GUI; use an isolated preview harness with mocked cleanup/config/startup/tray/BoostNet operations, plus native Windows screenshot tooling. Record screenshots and representative timing measurements, without claiming perfect FPS.
- [ ] Self-review the diff against the pre-existing working tree, document actual checks and unverified areas, and report to parent. No commit.
- [ ] Parent dispatches fresh read-only reviewer for complete diff, new files and evidence; fixes return to implementer and get a fresh reviewer.

## Decisions and progress

- Ruling: reuse the existing checkout and preserve its dirty baseline, per desktop app guidance; no new worktree or branch is needed for these uncommitted changes.
- Ruling: user's “直接按推荐做” opts out of further design/plan questions; proceed continuously.
- Baseline 2026-12-03: `python -m unittest discover -s tests -v`: 46 passed.
