// Fork addition (0.33.1-msu10): one-button Switch setup (py_modules/fork_ryubing.py), shown under
// Settings › Advanced. Installs the Ryubing flatpak when missing, puts the RomM server's Switch keys and
// firmware where Ryubing reads them, and links every downloaded Switch game's update/ and mod/.
// msu12: also links RetroDECK's "Ryubing (Standalone)" to the host flatpak.
// msu11: the setup runs on a backend thread; this polls its progress so a long first install shows movement.

import { useEffect, useRef, useState, FC } from "react";
import { PanelSection, PanelSectionRow, ButtonItem, Field } from "@decky/ui";
import { getForkRyubingProgress, setupForkRyubing, ForkRyubingProgress, ForkRyubingResult } from "../api/backend";

const IDLE_TEXT =
  "Ryubing 이 없으면 설치하고, RomM 의 스위치 키·펌웨어를 넣고, 받은 게임의 업데이트·한글패치를 연결합니다. Ryubing 을 닫고 누르세요.";

const STEP_TEXT: Record<string, string> = {
  check: "Ryubing 확인 중…",
  flatpak: "Ryubing 설치 중 (Flathub, 처음엔 런타임까지 받아 몇 분 걸립니다)…",
  retrodeck: "RetroDECK 에 Ryubing 연결 중…",
  keys: "키 받는 중…",
  firmware_download: "펌웨어 받는 중…",
  firmware_install: "펌웨어 설치 중…",
  games: "게임 연결 중…",
};

const POLL_MS = 1500;

function resultText(r: ForkRyubingResult): string {
  if (!r.success) return r.message;
  return [
    r.newly_installed ? "Ryubing 설치됨" : "Ryubing 확인됨",
    r.retrodeck === "no_permission" ? "RetroDECK 연결 권한 실패" : "RetroDECK 연결됨",
    `키 ${r.keys.length}개`,
    r.firmware ? `펌웨어 ${r.firmware.name}` : "펌웨어 없음(서버에 zip 없음)",
    `게임 ${r.games.length}개 연결`,
  ].join(" · ");
}

export const ForkRyubingSetup: FC = () => {
  const [p, setP] = useState<ForkRyubingProgress | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const poll = async () => {
    try {
      const next = await getForkRyubingProgress();
      setP(next);
      if (next.running) timer.current = setTimeout(() => void poll(), POLL_MS);
    } catch (e) {
      setError(`진행 상황을 읽지 못했습니다: ${String(e)}`);
    }
  };

  useEffect(() => {
    // A setup started before the panel was closed keeps running; pick it up again.
    void poll();
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mount-only resume of a running setup
  }, []);

  const run = async () => {
    setError(null);
    try {
      setP(await setupForkRyubing());
      timer.current = setTimeout(() => void poll(), POLL_MS);
    } catch (e) {
      setError(`설정을 시작하지 못했습니다: ${String(e)}`);
    }
  };

  const running = p?.running ?? false;
  let description = IDLE_TEXT;
  if (error) description = error;
  else if (running && p) description = [STEP_TEXT[p.step] ?? "진행 중…", p.detail].filter(Boolean).join(" ");
  else if (p?.result) description = resultText(p.result);

  return (
    <PanelSection title="스위치">
      <PanelSectionRow>
        <Field label="Ryubing 설정" description={description} focusable={true} bottomSeparator="none" />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" bottomSeparator="none" disabled={running} onClick={() => void run()}>
          {running ? "설정 중…" : "스위치 설정 (Ryubing)"}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
};
