import { useState } from "react";
import { version } from "../package.json";
import type { StorageEstimate } from "./blocks/storageEstimate";
import type { DiagnosticIds, DownloadErrorCode, DownloadStage } from "./room/RoomConnection";

export function formatBytes(bytes: number) {
  const unit = bytes >= 1024 ** 3 ? 3 : bytes >= 1024 ** 2 ? 2 : bytes >= 1024 ? 1 : 0;
  const amount = unit === 0 ? bytes : Math.ceil(bytes / 1024 ** unit * 100) / 100;
  return `${amount.toLocaleString("ru", { maximumFractionDigits: 2 })} ${["Б", "КиБ", "МиБ", "ГиБ"][unit]}`;
}

export function SpacePreview({ estimate }: { estimate: StorageEstimate }) {
  const { fileBytes, opfsAvailable } = estimate;
  return <section aria-label="Оценка места" data-testid="space-estimate" data-file-bytes={fileBytes}>
    <p>OPFS в профиле браузера · до {formatBytes(fileBytes)} дополнительно, плюс служебные данные.</p>
    <p>{opfsAvailable === null ? "Остаток квоты браузера неизвестен." :
      `По квоте браузера доступно около ${formatBytes(opfsAvailable)}.`}
      {opfsAvailable !== null && opfsAvailable < fileBytes && " Квоты может не хватить."}
      {" "}Проверьте свободное место на диске профиля.</p>
    <p>Итоговый файл · около {formatBytes(fileBytes)} на выбранном диске. Проверьте свободное место на этом диске.</p>
  </section>;
}

export function CopyDiagnostics({ ids, stage, disconnected, code }: {
  ids: DiagnosticIds; stage: DownloadStage; disconnected: boolean; code: DownloadErrorCode | null;
}) {
  const report = [
    `SwarmDownload ${version}`,
    `Stage=${stage}`,
    `Connection=${disconnected ? "reconnecting" : "connected"}`,
    `Error=${code ?? (disconnected ? "COORDINATOR_OFFLINE" : "none")}`,
    `DiagnosticRoomId=${ids.roomId}`,
    `DiagnosticParticipantId=${ids.participantId}`
  ].join("\n");
  const [copied, setCopied] = useState("");
  const [manual, setManual] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(report);
      setCopied(report);
      setManual(false);
    } catch {
      setManual(true);
    }
  }

  return <div>
    <button type="button" onClick={() => void copy()}>Скопировать диагностику</button>
    <small aria-live="polite">{copied === report && " Диагностика скопирована."}</small>
    {manual && <label>Текст диагностики<textarea readOnly value={report} onFocus={event => event.target.select()}/></label>}
  </div>;
}
