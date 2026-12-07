// Fork addition (0.33.1-msu10): one-button Switch setup (py_modules/fork_ryubing.py), shown under
// Settings › Advanced. Installs the Ryubing flatpak when missing, puts the RomM server's Switch keys and
// firmware where Ryubing reads them, and links every downloaded Switch game's update/ and mod/.

import { useState, FC } from "react";
import { PanelSection, PanelSectionRow, ButtonItem, Field } from "@decky/ui";
import { setupForkRyubing } from "../api/backend";

type State = { kind: "idle" } | { kind: "working" } | { kind: "done"; text: string } | { kind: "failed"; text: string };

const IDLE_TEXT =
  "Ryubing 이 없으면 설치하고, RomM 의 스위치 키·펌웨어를 넣고, 받은 게임의 업데이트·한글패치를 연결합니다. Ryubing 을 닫고 누르세요.";

export const ForkRyubingSetup: FC = () => {
  const [state, setState] = useState<State>({ kind: "idle" });

  const run = async () => {
    setState({ kind: "working" });
    try {
      const r = await setupForkRyubing();
      if (!r.success) {
        setState({ kind: "failed", text: r.message });
        return;
      }
      const parts = [
        r.newly_installed ? "Ryubing 설치됨" : "Ryubing 확인됨",
        `키 ${r.keys.length}개`,
        r.firmware ? `펌웨어 ${r.firmware.name}` : "펌웨어 없음(서버에 zip 없음)",
        `게임 ${r.games.length}개 연결`,
      ];
      setState({ kind: "done", text: parts.join(" · ") });
    } catch (e) {
      setState({ kind: "failed", text: `설정하지 못했습니다: ${String(e)}` });
    }
  };

  const description =
    state.kind === "done" || state.kind === "failed"
      ? state.text
      : state.kind === "working"
        ? "진행 중… 처음이면 설치와 펌웨어 받기로 몇 분 걸립니다."
        : IDLE_TEXT;

  return (
    <PanelSection title="스위치">
      <PanelSectionRow>
        <Field label="Ryubing 설정" description={description} focusable={true} bottomSeparator="none" />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem
          layout="below"
          bottomSeparator="none"
          disabled={state.kind === "working"}
          onClick={() => void run()}
        >
          {state.kind === "working" ? "설정 중…" : "스위치 설정 (Ryubing)"}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
};
