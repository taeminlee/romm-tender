// Fork addition (0.33.1-msu17): send a diagnostic bundle (Switch/Ryubing state, emulator and Tender logs) to the
// RomM server's add-on (py_modules/fork_diag.py), shown under Settings › Advanced, instead of photographing a terminal.

import { useState, FC } from "react";
import { PanelSection, PanelSectionRow, ButtonItem, Field } from "@decky/ui";
import { sendForkDiag } from "../api/backend";

type State = { kind: "idle" } | { kind: "working" } | { kind: "done"; text: string } | { kind: "failed"; text: string };

const IDLE_TEXT = "스위치·Ryubing 상태와 에뮬레이터·Tender 로그를 내 RomM 서버로 보냅니다. 문제가 생긴 직후에 누르세요.";

export const ForkDiagSend: FC = () => {
  const [state, setState] = useState<State>({ kind: "idle" });

  const run = async () => {
    setState({ kind: "working" });
    try {
      const r = await sendForkDiag();
      setState(
        r.success
          ? { kind: "done", text: `보냄: ${r.saved} (${Math.round(r.bytes / 1024)} KB)` }
          : { kind: "failed", text: r.message },
      );
    } catch (e) {
      setState({ kind: "failed", text: `보내지 못했습니다: ${String(e)}` });
    }
  };

  const description =
    state.kind === "done" || state.kind === "failed" ? state.text : state.kind === "working" ? "보내는 중…" : IDLE_TEXT;

  return (
    <PanelSection title="진단">
      <PanelSectionRow>
        <Field label="진단 로그" description={description} focusable={true} bottomSeparator="none" />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" bottomSeparator="none" disabled={state.kind === "working"} onClick={() => void run()}>
          {state.kind === "working" ? "보내는 중…" : "진단 로그 보내기"}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
};
