// Fork addition (0.33.1-msu26): one-button PC-98 setup (py_modules/fork_pc98.py), under Settings › Advanced.
// Sets the np2kai core's speed and pad-to-keyboard mapping and a RetroArch remap for adventure games.

import { useState, FC } from "react";
import { PanelSection, PanelSectionRow, ButtonItem, Field } from "@decky/ui";
import { setupForkPc98 } from "../api/backend";

const IDLE_TEXT =
  "np2kai 코어를 어드벤처 게임용으로 맞춥니다: CPU 배수 16 · 방향키=커서 · A=Return · B=ESC · X=Space · Y=BackSpace · R2=마우스 클릭 · L2=ESC · 오른쪽 스틱=마우스 · NP2 메뉴=L3. 게임을 끈 상태에서 누르세요.";

export const ForkPc98Setup: FC = () => {
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState(IDLE_TEXT);

  const run = async () => {
    setBusy(true);
    try {
      const r = await setupForkPc98();
      setText(
        r.success
          ? `설정했습니다 (옵션 파일 ${r.options ?? 0}개 · 버튼 리매핑). 다음 PC-98 실행부터 적용됩니다.`
          : (r.message ?? "실패"),
      );
    } catch (e) {
      setText(`설정하지 못했습니다: ${String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <PanelSection title="PC-98">
      <PanelSectionRow>
        <Field label="PC-98 설정" description={text} focusable={true} bottomSeparator="none" />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" bottomSeparator="none" disabled={busy} onClick={() => void run()}>
          {busy ? "설정 중…" : "PC-98 설정 (어드벤처)"}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
};
