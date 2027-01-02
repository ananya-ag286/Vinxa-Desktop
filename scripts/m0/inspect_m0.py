"""Developer-only, operator-directed M0. No production registration or background inspection."""
from __future__ import annotations

import argparse
import re
import secrets
import sys
import time

from findings import ANSWERS, LIMIT, QUESTIONS, REASONS, TARGETS, Findings, save
from windows_probe import ROOT, Finish, Pause, Picker, Probe, SelectedWindow, Stop, controls


def countdown(instruction: str) -> None:
    print(instruction, "\nHover within 5 seconds. Do not click. Keep the console focused.", flush=True)
    for _ in range(50):
        controls()
        time.sleep(0.1)


class Inspection:
    def __init__(self, picker: Picker, findings: Findings) -> None:
        self.picker = picker
        self.findings = findings
        self.salt = secrets.token_hex(16)
        self.binding: str | None = None
        self.worker: Probe | None = None
        self.guard: SelectedWindow | None = None
        self.selected = None

    def close(self) -> None:
        if self.worker:
            self.worker.close()
            self.worker = None

    def state(self) -> str:
        if self.guard is None:
            raise Stop
        return self.guard.state()

    def check(self, point: tuple[int, int] | None = None) -> None:
        state = self.state()
        if self.selected is None or state != "ready":
            raise Stop(state)
        if point is not None and self.picker.at(point) != self.selected.hwnd:
            raise Stop("scope")

    def bind(self) -> None:
        countdown("Point at a stable meeting-only control, e.g. the Leave button. Never click it.")
        point = self.picker.point()
        selected, app = self.picker.pick(point)
        if self.selected is not None and self.selected != selected:
            raise Stop("changed")
        self.selected = selected
        self.guard = SelectedWindow(selected)
        print(f"Selected one {app} window. Keep the control visible and the pointer still.")
        if input("Type START to authorize this window and anchor only, or Enter to cancel: ").strip() != "START":
            raise Finish
        self.check(point)
        self.worker = Probe()
        self.check(point)
        reply = self.worker.request("bind", hwnd=selected.hwnd, owner=selected.pid, x=point[0], y=point[1], salt=self.salt)
        self.check(point)
        token = reply.get("binding", "")
        if not re.fullmatch(r"[a-zA-Z0-9+/]{43}=", token) or (self.binding and self.binding != token):
            raise Stop("changed")
        self.binding = token
        self.findings.app = app
        self.findings.bound = True
        self.findings.value_present = reply.get("valuePresent") is True
        print("Bound. Only request samples on the intended synthetic evidence. P pauses, S stops.")

    def sample(self, kind: str) -> None:
        assert self.worker
        countdown(TARGETS[kind])
        point = self.picker.point()
        continuation = False
        series = kind in ("caption", "indicator")
        deadline = time.monotonic() + (8 if series else 0)
        while True:
            controls()
            self.check(point)
            if len(self.findings.cost) >= LIMIT:
                raise Finish
            reply = self.worker.request(kind, x=point[0], y=point[1], continuation=continuation)
            continuation = True
            self.check(point)
            self.findings.sample(kind, reply)
            if time.monotonic() >= deadline:
                break
            time.sleep(0.25)
        print("Recorded", kind, "|", ", ".join(sorted(self.findings.shapes[kind])),
              "| total point samples", len(self.findings.cost))

    def minimize(self) -> None:
        assert self.worker
        print("Minimize the chosen window, then restore it within 20 seconds. No UIA reads while minimized.")
        end = time.monotonic() + 20
        saw_minimized = False
        while time.monotonic() < end:
            controls()
            state = self.state()
            if state == "minimized":
                saw_minimized = self.findings.minimized = True
            elif state != "ready":
                raise Stop(state)
            elif saw_minimized:
                self.worker.request("check")
                self.check()
                self.findings.restored = True
                print("Restoration and original binding confirmed.")
                return
            time.sleep(0.1)
        self.check()
        print("No complete minimize/restore cycle measured.")

    def run(self) -> None:
        keys = list(TARGETS)
        while True:
            try:
                self.bind()
                while True:
                    print("\n1 Speaker  2 Caption  3 Namesake A  4 Namesake B  5 Roster  6 Self  7 Speaking")
                    cmd = input("8 Minimize/restore  9 Recheck binding  V Review  P Pause  S Stop and review > ").strip().lower()
                    if cmd == "p":
                        raise Pause
                    if cmd == "s":
                        return
                    if cmd == "v":
                        print(self.findings.markdown())
                    elif cmd == "9":
                        self.check()
                        assert self.worker
                        self.worker.request("check")
                        self.check()
                        print("Original binding still matched at this instant.")
                    elif cmd == "8":
                        self.minimize()
                    elif cmd in "1234567" and len(cmd) == 1:
                        self.sample(keys[int(cmd) - 1])
            except Pause:
                self.close()
                if input("Paused. R to reauthorize the same anchor, Enter to finish: ").strip().lower() != "r":
                    return
            except Finish:
                return
            finally:
                self.close()


def supervise(findings: Findings) -> bool:
    print("Vinxa M0 | developer inspection | synthetic accounts only")
    print("Use a dedicated single-tab meeting window beside this console. Close chat, sharing, overlays and personal content.")
    print("Point only at the instructed synthetic elements. Text leaves may be compared in memory.")
    print("Stop before changing meeting or exposing other content. No audio, images or cloud calls.")
    if input("Type SYNTHETIC to consent to this supervised test: ").strip() != "SYNTHETIC":
        return False
    try:
        Inspection(Picker(), findings).run()
    except (Stop, OSError, ValueError, KeyError, TypeError) as exc:
        findings.failed = True
        if isinstance(exc, Stop) and str(exc) in REASONS:
            findings.reason = str(exc)
        print("Inspection interrupted.", REASONS[findings.reason])
    return findings.bound or findings.failed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Synthetic bridge check only. No UIA queries or report.")
    if parser.parse_args().check:
        probe = Probe(synthetic=True)
        try:
            probe.request("bind", owner=77, hwnd=42, node=4, salt="synthetic")
            result = probe.request("caption", label="Synthetic", node=5, id="test-2")
            if result["shape"] != "mixed-digits" or not result["hasText"]:
                raise Stop
            print("PASS: synthetic PowerShell bridge. No windows inspected.")
        finally:
            probe.close()
        return
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise Stop
    findings = Findings()
    if not supervise(findings):
        print("Cancelled. No report.")
        return
    print("Inspection stopped. Owner checks: Y yes, N no, X unavailable, Enter unknown. No free text.")
    for key, question in QUESTIONS.items():
        answer = input(question + " ").strip().lower()
        findings.answers[key] = answer if answer in ANSWERS else "u"
    print(findings.markdown())
    if input("Save this sanitized local report? [y/N] ").strip().lower() == "y":
        print("Saved under test-results/m0/", save(ROOT, findings).name, sep="")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError, Finish):
        print("\nInspection cancelled.")
    except Exception:
        print("Helper stopped. Check Windows PowerShell, UI Automation availability and console permissions.")
        sys.exit(1)
