// Fork addition (0.33.1-msu17): send a diagnostic bundle (Switch/Ryubing state, emulator and Tender logs) to the
// RomM server's add-on (py_modules/fork_diag.py), shown under Settings › Advanced, instead of photographing a terminal.
// msu24: a switch for RetroArch's verbose file log, which RetroDECK leaves off.

import { useEffect, useState, FC } from "react";
import { PanelSection, PanelSectionRow, ButtonItem, Field, ToggleField } from "@decky/ui";
import { getForkRaLogging, sendForkDiag, setForkRaLogging } from "../api/backend";

type State = { kind: "idle" } | { kind: "working" } | { kind: "done"; text: string } | { kind: "failed"; text: string };

const IDLE_TEXT = "스위치·Ryubing 상태와 에뮬레이터·Tender 로그를 내 RomM 서버로 보냅니다. 문제가 생긴 직후에 누르세요.";

export const ForkDiagSend: FC = () => {
  const [state, setState] = useState<State>({ kind: "idle" });
  const [raLog, setRaLog] = useState<boolean | null>(null);
  const [raNote, setRaNote] = useState<string>("");

  useEffect(() => {
    getForkRaLogging()
      .then((r) => setRaLog(r.enabled))
      .catch(() => setRaLog(null));
  }, []);

  const toggleRaLog = async (on: boolean) => {
    try {
      const r = await setForkRaLogging(on);
      if (r.success) {
        setRaLog(r.enabled);
        setRaNote(r.enabled ? "켜짐: 문제 게임을 실행한 뒤 진단 로그를 보내세요." : "꺼짐");
      } else {
        setRaNote(r.message);
      }
    } catch (e) {
      setRaNote(`바꾸지 못했습니다: ${String(e)}`);
    }
  };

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
      {raLog !== null && (
        <PanelSectionRow>
          <ToggleField
            label="RetroArch 상세 로그"
            description={raNote || "RetroArch 에뮬레이터 문제를 볼 때만 켜세요. 로그 파일이 진단에 들어갑니다."}
            checked={raLog}
            onChange={(on: boolean) => void toggleRaLog(on)}
            bottomSeparator="none"
          />
        </PanelSectionRow>
      )}
    </PanelSection>
  );
};
