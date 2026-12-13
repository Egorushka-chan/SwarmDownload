import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import type { Participant, RoomSnapshot } from "../room/RoomConnection";
import type { CopyProgress } from "../room/CopyProgress";
import { routeName, type Route } from "../room/PeerConnection";
import { formatBytes } from "../DownloadSupport";
import { go, Icon } from "./Shell";
import { CopyStatus } from "./CopyStatus";
import { mountRoutes } from "./routes";

const colors = ["var(--ice)", "var(--coral)", "var(--gold)"];

function PeerRoute({ slot, route }: { slot: string; route?: Route }) {
  return (
    <code
      data-testid="peer-route"
      data-peer={slot}
      data-local-candidate={route?.local}
      data-remote-candidate={route?.remote}
      data-protocol={route?.protocol}
      data-relay-protocol={route?.relayProtocol ?? undefined}
    >
      {route ? routeName(route) : "Соединение…"}
    </code>
  );
}

function CopyBar({
  member,
  progress,
  size,
  selected,
  online,
  names,
  viewer,
  room,
  localError,
}: {
  member: Participant;
  progress?: CopyProgress | null;
  size: number;
  selected: string;
  online: boolean;
  viewer: string;
  room: RoomSnapshot;
  localError?: string;
  names: Map<string, string>;
}) {
  const { httpBytes = 0, peerBytes = 0, contributors = {} } = progress ?? {};
  const bytes = httpBytes + peerBytes;
  const percent = size ? Math.floor((bytes / size) * 100) : 0;
  const width = (value: number) => (size ? (100 * value) / size : 0) + "%";
  const senders = Object.entries(contributors);
  const unknown = peerBytes - senders.reduce((sum, [, n]) => sum + n, 0);
  const active = online && progress?.stage === "downloading";
  return (
    <div
      className="copyBar"
      data-testid="copy-progress"
      data-peer={member.slot}
      data-http={progress?.httpBytes}
      data-p2p={progress?.peerBytes}
      data-stage={progress?.stage}
      data-phase={progress?.phase}
      data-processed={progress?.processed}
    >
      <div className="barCaption">
        <span>
          <strong>{member.name}</strong>
          {progress && <> · {Math.ceil(bytes / room.blockSize)} из {Math.ceil(size / room.blockSize)} бл. · {formatBytes(bytes)}</>}
        </span>
        <b className="percent">{progress ? percent + "%" : "—"}</b>
      </div>
      <div className="barLine">
        <div className="shell">
          <div
            className="track gauge"
            data-copy={member.id}
            data-progress={size ? bytes / size : 0}
            data-inputs={active ? progress.receiving.join(" ") : ""}
            data-http-active={active && progress.httpActive}
            data-finished={progress?.stage === "completed"}
            role="progressbar"
            aria-label={"Копия " + member.name}
            aria-valuenow={progress ? percent : undefined}
          >
            <div className="aura" aria-hidden="true">
              <i />
            </div>
            <canvas aria-hidden="true" />
            <div className="fallback" hidden>
              <i className="direct" style={{ width: width(httpBytes) }} />
              <i className="shared" style={{ width: width(peerBytes) }} />
            </div>
          </div>
        </div>
      </div>
      <div className="copyStats">
        <div className="breakdown">
          <span>
            <b>HTTP</b>
            {progress ? formatBytes(httpBytes) : "—"}
          </span>
          <span>
            <b>P2P</b>
            {progress ? formatBytes(peerBytes) : "—"}
          </span>
        </div>
        <div className="bySender">
          {senders.map(([id, n]) => (
            <span key={id} data-lit={id === selected} data-sender={id} data-bytes={n}>
              {id === viewer ? "От вас" : names.get(id) ?? "Вышел · " + id.slice(0, 6)} {formatBytes(n)}
            </span>
          ))}
          {unknown > 0 && <span>Неизвестный отправитель · {formatBytes(unknown)}</span>}
        </div>
      </div>
      <CopyStatus member={member} room={room} online={online} progress={progress} localError={localError} />
    </div>
  );
}

export function Flow({
  room,
  participant,
  local,
  localError,
  routes,
  offline,
  status,
  aggregate,
  children,
}: {
  room: RoomSnapshot;
  participant: Participant;
  localError: string;
  local: CopyProgress | null;
  routes: ReadonlyMap<string, Route>;
  offline: boolean;
  status: string;
  aggregate: string;
  children: ReactNode;
}) {
  const [mine, setMine] = useState(false);
  const [fold, setFold] = useState(false);
  const [highlight, setHighlight] = useState("");
  const diagram = useRef<HTMLDivElement>(null);
  const members = room.participants;
  const names = new Map(members.map((m) => [m.id, m.name]));
  const selected = names.has(highlight) ? highlight : "";
  const tone = (m: Participant) => colors[m.slot.charCodeAt(0) - 65];
  const chosen = members.find((m) => m.id === selected);
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (
        e.altKey ||
        e.ctrlKey ||
        e.metaKey ||
        document.querySelector("dialog[open]") ||
        (e.target as Element)?.matches?.("input,textarea,select,[contenteditable]")
      )
        return;
      if (e.key === "1" || e.key === "2") setMine(e.key === "2");
      if (e.key === "Escape") setHighlight("");
    }
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);
  useEffect(() => mountRoutes(diagram.current), []);
  return (
    <>
      <section aria-label="Участники комнаты">
        <div className="toolbar">
          <div className="meta">
            <Icon name="file" />
            <strong role="status">{status || "Подготовка"}</strong>
            <span>HTTP · {aggregate}</span>
          </div>
          <button
            id="quick"
            onClick={() => {
              setFold(false);
              requestAnimationFrame(() => go("settings"));
            }}
          >
            <Icon name="adjust" />
            Участники <span className="counter">{members.length}</span>
          </button>
        </div>
        <div
          id="diagram"
          className="live"
          data-size={room.source?.size}
          data-block-size={room.blockSize}
          data-mine={mine}
          ref={diagram}
          data-selected={selected}
          style={{ "--selected": chosen ? tone(chosen) : "var(--ice)" } as CSSProperties}
        >
          <canvas aria-hidden="true" className="paths" />
          <div id="source">
            <div className="orbit">
              <Icon name="server" />
            </div>
            <b>Источник</b>
            <small>HTTP</small>
          </div>
          <div className="roster">
            {members.map((m) => (
              <div className="peer" data-slot={m.slot} key={m.id} style={{ "--tone": tone(m) } as CSSProperties}>
                <button
                  className="user"
                  aria-pressed={selected === m.id}
                  onClick={() => setHighlight(selected === m.id ? "" : m.id)}
                >
                  <b className="avatar" data-member={m.id} aria-hidden="true">
                    {Array.from(m.name)[0]}
                  </b>
                  <span className="ident">
                    <span className="who">
                      <strong>{m.name}</strong>
                      {m.id === participant.id && <small>Вы</small>}
                    </span>
                    <span
                      data-testid="member-http-speed"
                      data-peer={m.slot}
                      data-rate={m.httpBytesPerSecond ?? undefined}
                    >
                      HTTP ·{" "}
                      {m.httpBytesPerSecond === null
                        ? "Оценка…"
                        : (m.httpBytesPerSecond / 1024 ** 2).toLocaleString("ru", { maximumFractionDigits: 2 }) +
                          " МиБ/с"}
                    </span>
                    {m.id !== participant.id && <PeerRoute slot={m.slot} route={routes.get(m.id)} />}
                    {!m.sourceVerified && <small>Источник ожидает проверки</small>}
                  </span>
                </button>
              </div>
            ))}
          </div>
          <div className="copies">
            {(mine ? [participant] : members).map((m) => (
              <CopyBar
                key={m.id}
                member={m}
                size={room.source?.size ?? 0}
                progress={m.id === participant.id ? local : m.progress}
                selected={selected}
                names={names}
                room={room}
                viewer={participant.id}
                localError={m.id === participant.id ? localError : undefined}
                online={!offline || m.id === participant.id}
              />
            ))}
          </div>
        </div>
      </section>
      <section id="settings">
        <div className="settingHead">
          <h2 id="settingTitle" tabIndex={-1}>
            Настройки сессии
          </h2>
          <div className="viewControls" id="viewControls" hidden={fold}>
            <div className="switch" role="group" aria-label="Что показывать на схеме" aria-describedby="viewHint" id="viewMode">
            <button aria-pressed={!mine} aria-keyshortcuts="1" onClick={() => setMine(false)}>
              <Icon name="people" />
              Вся комната
            </button>
            <button aria-pressed={mine} aria-keyshortcuts="2" onClick={() => setMine(true)}>
              <Icon name="laptop" />
              Моя копия
            </button>
          </div>
            <button type="button" className="round viewHelp" popoverTarget="viewHint" aria-label="Что показывают режимы просмотра">?</button>
          </div>
          <button id="fold" aria-expanded={!fold} onClick={() => setFold(!fold)}>
            <span>{fold ? "Развернуть" : "Свернуть"}</span>
            <Icon name="chevron" />
          </button>
        </div>
        <div hidden={fold}>
          <div id="viewHint" popover="auto">
            <strong>Режимы просмотра</strong>
            <p>«Вся комната» показывает отдельную полосу загрузки для каждого участника.</p>
            <p>«Моя копия» показывает только ваш файл и вклад других участников.</p>
            <button type="button" className="small" popoverTarget="viewHint" popoverTargetAction="hide">Понятно</button>
          </div>
          {children}
        </div>
      </section>
    </>
  );
}
