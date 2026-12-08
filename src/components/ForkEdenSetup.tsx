// Fork addition (0.33.1-msu18): one-button Switch setup for Eden (py_modules/fork_eden.py), shown under
// Settings › Advanced. Replaces the Ryubing button (msu10–17): Eden is fetched from its official release feed
// when no AppImage is on the Deck, unpacked into RetroDECK's external components, and given the RomM server's
// Switch keys and firmware, the ROM folder for updates, and each game's mods. The setup runs on a backend thread;
// this polls its progress.

import { useEffect, useRef, useState, FC } from "react";
import { PanelSection, PanelSectionRow, ButtonItem, Field } from "@decky/ui";
import { getForkEdenProgress, setupForkEden, ForkEdenProgress, ForkEdenResult } from "../api/backend";

const IDLE_TEXT =
  "Eden 을 받아 RetroDECK 에 넣고, RomM 의 스위치 키·펌웨어와 받은 게임의 업데이트·한글패치를 연결합니다. 코어는 Ryubing (Standalone) 을 고르세요 (RetroDECK 버그로 그 자리에서 Eden 이 켜집니다).";

const STEP_TEXT: Record<string, string> = {
  check: "Eden 확인 중…",
  download: "Eden 받는 중…",
  component: "Eden 을 RetroDECK 에 넣는 중…",
  keys: "키 받는 중…",
  firmware_download: "펌웨어 받는 중…",
  firmware_install: "펌웨어 설치 중…",
  games: "게임 연결 중…",
};

const POLL_MS = 1500;

function resultText(r: ForkEdenResult): string {
  if (!r.success) return r.message;
  return [
    `Eden ${r.appimage.replace(/\.AppImage$/i, "")} ${r.component === "installed" ? "넣음" : "그대로"}`,
    r.launcher === "kept" ? "직접 둔 실행기 유지" : "코어: Ryubing (Standalone) 으로 실행",
    r.sleep ? "잠자기 대응" : "잠자기 대응 실패",
    `키 ${r.keys.length}개`,
    r.firmware ? `펌웨어 ${r.firmware.name}` : "펌웨어 없음(서버에 zip 없음)",
    `한글패치 ${r.games.length}개`,
  ].join(" · ");
}

export const ForkEdenSetup: FC = () => {
  const [p, setP] = useState<ForkEdenProgress | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const poll = async () => {
    try {
      const next = await getForkEdenProgress();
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
      setP(await setupForkEden());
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
        <Field label="Eden 설정" description={description} focusable={true} bottomSeparator="none" />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" bottomSeparator="none" disabled={running} onClick={() => void run()}>
          {running ? "설정 중…" : "스위치 설정 (Eden)"}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
};
