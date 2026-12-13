import { useId } from "react";
import type { Participant, RoomSnapshot } from "../room/RoomConnection";
import type { CopyProgress } from "../room/CopyProgress";
import { Icon } from "./Shell";
import "./copyStatus.css";

type Props = {
  member: Participant;
  room: RoomSnapshot;
  progress?: CopyProgress | null;
  online: boolean;
  localError?: string;
};

const issues = {
  source: ["Нет доступа", "Не удалось получить файл по ссылке."],
  storage: ["Сбой записи", "Не удалось сохранить файл. Проверьте доступ и свободное место."],
  integrity: ["Сбой SHA‑256", "Проверка целостности не пройдена."],
  transfer: ["Ошибка", "Передача прервана."],
};

function describe({ member, room, progress, online, localError }: Props) {
  function state(label: string, detail: string, icon: string, ink: number, fraction = 1) {
    return { label, detail, icon, ink, fraction };
  }
  if (!online) return state("Нет связи", "Нет связи с координатором. Данные могут устареть.", "pause", 2);
  if (progress?.issue === "source" && progress.stage !== "failed")
    return state("Ссылка", localError || "Участнику нужно обновить ссылку. Обмен блоками может продолжаться.", "link", 2);
  if (progress?.stage === "failed" || localError) {
    const [label, detail] = issues[progress?.issue ?? "transfer"];
    return state(label, localError || detail, "close", 1);
  }
  if (member.digest) {
    const others = room.participants.filter(p => p.id !== member.id && p.digest);
    if ((room.reference && room.reference !== member.digest) || others.some(p => p.digest !== member.digest))
      return state("Сбой SHA‑256", "Хеши не совпали. Целостность файла не подтверждена.", "close", 1);
    if (room.reference || others.length)
      return state("Готово", room.reference ? "SHA-256 совпал с эталоном." : "SHA-256 совпал с другой копией.", "check", 6);
  }
  if (member.digest || progress?.stage === "completed")
    return state("Сверка", "Файл сохранён. Ожидается SHA-256 другой копии для сравнения.", "pause", 2);
  if (progress?.stage === "saving") {
    const verify = progress.phase === "verification";
    const fraction = Math.min(1, (progress.processed ?? 0) / (room.source?.size || 1));
    const label = verify ? "Проверка" : "Сборка";
    return state(label + " " + Math.floor(fraction * 100) + "%",
      verify ? "Повторно вычисляем SHA-256 сохранённого файла." : "Собираем файл из блоков и вычисляем SHA-256.",
      verify ? "offline" : "stack", verify ? 5 : 0, fraction);
  }
  if (progress?.stage === "downloading")
    return state("Загрузка", "Получаем блоки. Сборка начнётся после получения всех блоков.", "file", 0, 0);
  return state("Подготовка", member.sourceVerified ? "Источник проверен." : "Ожидается проверка источника.", "file", 0, 0);
}

export function CopyStatus(props: Props) {
  const id = useId();
  const { label, detail, icon, ink, fraction } = describe(props);
  return <>
    <button type="button" className="copyStatus" data-ink={ink} data-icon-name={icon}
      popoverTarget={id} aria-label={props.member.name + " · " + label + ". Подробнее"}>
      <span className="copyDial">
        <svg viewBox="0 0 44 44" aria-hidden="true">
          <circle cx="22" cy="22" r="20" opacity=".22" />
          <circle cx="22" cy="22" r="20" pathLength="100" strokeDasharray={fraction * 100 + " 100"} />
        </svg>
        <Icon name={icon} />
      </span>
      <small>{label}</small>
    </button>
    <div popover="auto" className="copyDetail" id={id}>
      <strong>{props.member.name} · {label}</strong>
      <p>{detail}</p>
      <button type="button" className="small" popoverTarget={id} popoverTargetAction="hide">Закрыть</button>
    </div>
  </>;
}
