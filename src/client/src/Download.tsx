import { useEffect, useMemo, useRef, type ReactNode, useState, type FormEvent } from "react";
import type { Checkpoint } from "./blocks/opfsMessages";
import { SourceAccessError } from "./blocks/httpRange";
import { estimateStorage, type StorageEstimate } from "./blocks/storageEstimate";
import { CopyDiagnostics, SpacePreview } from "./DownloadSupport";
import { displayError, type DownloadErrorCode, type DownloadStage, type ErrorStage,
  type Participant, type RoomConnection, type RoomSnapshot } from "./room/RoomConnection";
import {routeName, type Route} from "./room/PeerConnection";
import { transfer } from "./room/transfer";
import type { PeerReceipt } from "./room/BlockExchange";
import { DownloadRates } from "./room/DownloadRates";

import type { ExportProgress } from "./blocks/opfsMessages";
import { copyProgress, type CopyProgress } from "./room/CopyProgress";
import { Flow } from "./design/Flow";
import { Hero } from "./design/Shell";

type Picker = Window & { showSaveFilePicker?: (options: { suggestedName: string }) => Promise<FileSystemFileHandle> };

export function invitation(roomId: string) {
  const url = new URL(location.pathname, location.origin);
  url.hash = new URLSearchParams({ room: roomId }).toString();
  return url.href;
}

export function readInvitation() {
  const id = new URLSearchParams(location.hash.slice(1)).get("room");
  return id && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(id) ? id : null;
}

function formatRate(rate: number | null) {
  return rate === null ? "Оценка…" : `${(rate / 1024 ** 2).toLocaleString("ru", { maximumFractionDigits: 2 })} МиБ/с`;
}

function formatEta(seconds: number) {
  const total = Math.ceil(seconds);
  const minutes = Math.floor(total / 60);
  return minutes ? `${minutes} мин ${total % 60} с` : `${total} с`;
}

export function Download({ session, room, participant, disconnected, routes, children }: {
  routes: ReadonlyMap<string, Route>; children: ReactNode;
  session: RoomConnection; room: RoomSnapshot; participant: Participant; disconnected: boolean;
}) {
  const [output, setOutput] = useState<FileSystemFileHandle | null>(null);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [sourceError, setSourceError] = useState("");
  const [source, setSource] = useState("");
  const [estimate, setEstimate] = useState<StorageEstimate>();
  const [estimating, setEstimating] = useState(false);
  const [stage, setStage] = useState<DownloadStage>("ready");
  const [errorCode, setErrorCode] = useState<DownloadErrorCode | null>(null);
  const [blockErrors, setBlockErrors] = useState<{start: number; end: number}[]>([]);
  const [replaceSource, setReplaceSource] = useState<((url: string) => void) | null>(null);
  const [busy, setBusy] = useState(false);
  const [count, setCount] = useState(0);
  const [mapPage, setMapPage] = useState(0);
  const rates = useRef<DownloadRates | null>(null);
  const [localRates, setLocalRates] = useState({ committed: 0, peer: 0 });
  const [checkpoints, setCheckpoints] = useState(new Map<number, Checkpoint>());
  const [receipts, setReceipts] = useState<PeerReceipt[]>([]);
  const [result, setResult] = useState<{ digest: string }>();
  const waitingForA = participant.slot !== "A" && !room.source?.complete;
  const job = room.assignments.find(lease => lease.participantId === participant.id);
  const peersWithDigest = room.participants.filter(other => other.id !== participant.id && other.digest);
  const resultLabel = result && (peersWithDigest.some(other => other.digest !== result.digest) ? "Failed" :
    room.reference ? "Verified" : peersWithDigest.length > 0 ? "Consistent" : "Ожидается сверка копий");
  const aggregate = room.participants.reduce((sum, member) => sum + (member.httpBytesPerSecond ?? 0), 0);
  const size = room.source?.size ?? 0;
  const [inputs,setInputs] = useState(new Set<string>());
  const [exportProgress, setExportProgress] = useState<ExportProgress>();
  const issue: CopyProgress["issue"] = sourceError ? "source" : !error ? undefined :
    error.includes("SHA-256") || errorCode === "BLOCK_INTEGRITY" ? "integrity" :
    errorCode === "SOURCE_ACCESS" || errorCode === "SOURCE_CHECK_FAILED" ? "source" :
    errorCode === "SAVE_FAILED" || errorCode === "STORAGE_CHECK_FAILED" ? "storage" : "transfer";
  const totals = useMemo(() => {
    if (!count || !size || stage === "preflight" || stage === "ready") return null;
    return copyProgress(checkpoints, size, room.blockSize, inputs, error ? "failed" : stage);
  }, [checkpoints, count, size, room.blockSize, inputs, stage, error]);
  const progress = useMemo(() => totals && {
    ...totals, ...(totals.stage === "saving" ? exportProgress : {}), issue
  }, [totals, exportProgress, issue]);
  useEffect(() => {
    if (progress && participant.sourceVerified) session.reportProgress(progress);
  }, [progress, participant.sourceVerified, session]);
  const savedBytes = progress ? progress.httpBytes + progress.peerBytes : 0;
  const remaining = Math.max(0, size - savedBytes);
  const eta = remaining > 0 && localRates.committed > 0 ? remaining / localRates.committed : null;
  const firstVisibleBlock = mapPage * 256;

  useEffect(() => {
    if (!busy) return;
    const id = window.setInterval(() => {
      if (rates.current) setLocalRates(rates.current.read());
    }, 1000);
    return () => window.clearInterval(id);
  }, [busy]);

  async function pickOutput() {
    try {
      const picker = (window as Picker).showSaveFilePicker;
      if (!picker) throw new Error("Для выбора файла откройте приложение в поддерживаемом браузере по HTTPS или localhost.");
      setOutput(await picker.call(window, { suggestedName: "swarm-download.bin" }));
      setEstimate(undefined);
      setError("");
    } catch (error) {
      if (!(error instanceof DOMException && error.name === "AbortError")) setError(displayError(error));
    }
  }

  function sourceUrl() {
    const url = new URL(source);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password)
      throw new Error("Укажите личную прямую HTTP(S)-ссылку на файл.");
    return url.href;
  }

  function reportFailure(at: ErrorStage, code: DownloadErrorCode) {
    setErrorCode(code);
    session.reportDownloadError(at, code);
  }

  async function checkSpace() {
    if (!output || busy || estimating || disconnected) return;
    setEstimating(true);
    setEstimate(undefined);
    setStage("preflight");
    setError("");
    setErrorCode(null);
    try {
      setEstimate(await estimateStorage(sourceUrl(), room.source?.size,
        AbortSignal.any([session.signal, AbortSignal.timeout(20_000)])));
      setStage("ready");
    } catch (failure) {
      setError(displayError(failure));
      reportFailure("preflight", failure instanceof SourceAccessError ? "SOURCE_ACCESS" : "STORAGE_CHECK_FAILED");
    } finally {
      setEstimating(false);
    }
  }

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!output || (!estimate && !busy) || estimating || (busy && !replaceSource) ||
        disconnected || waitingForA || result) return;
    let url: string;
    try {
      url = sourceUrl();
    } catch {
      (busy ? setSourceError : setError)("Укажите личную прямую HTTP(S)-ссылку на файл.");
      return;
    }
    if (busy) {
      replaceSource?.(url);
      setSource("");
      return;
    }

    setError("");
    setErrorCode(null);
    setSourceError("");
    setBlockErrors([]);
    setBusy(true);
    setInputs(new Set());
    setCheckpoints(new Map());
    setReceipts([]);
    setExportProgress(undefined);
    setCount(0);
    setMapPage(0);
    rates.current = new DownloadRates();
    setLocalRates({ committed: 0, peer: 0 });
    let transferStage: ErrorStage = "checking-source";
    try {
      setResult(await transfer(session, room, participant, url, output, {
        status: setStatus, layout: setCount, exportProgress: setExportProgress,
        stage: next => { transferStage = next; setStage(next); },
        replacement: submit => setReplaceSource(() => submit),
        sourceError: failure => {
          setSourceError(failure === null ? "" : displayError(failure));
          setErrorCode(failure === null ? null : failure instanceof SourceAccessError ? "SOURCE_ACCESS" : "SOURCE_CHECK_FAILED");
        },
        integrityError: (start, end) => {
          setBlockErrors(previous => [...previous, { start, end }]);
          reportFailure("downloading", "BLOCK_INTEGRITY");
        },
        checkpoint: (entry, bytes) => {
          if (bytes > 0) rates.current?.add(bytes, entry.source === "P2P");
          setCheckpoints(previous => new Map(previous).set(entry.index, entry));
        },
        activity: (sender, active) => setInputs(previous => {
          if (previous.has(sender) === active) return previous;
          const next = new Set(previous);
          if (active) next.add(sender);
          else next.delete(sender);
          return next;
        }),
        received: entry => setReceipts(previous => previous.some(receipt => receipt.index === entry.index)
          ? previous : [...previous.slice(-63), entry])
      }));
      setSource("");
      setStage("completed");
      setStatus("Файл сохранён");
    } catch (error) {
      setError(displayError(error));
      setStatus("");
      reportFailure(transferStage, error instanceof SourceAccessError ? "SOURCE_ACCESS" :
        transferStage === "checking-source" ? "SOURCE_CHECK_FAILED" :
        transferStage === "saving" ? "SAVE_FAILED" : "TRANSFER_FAILED");
    } finally {
      setBusy(false);
      setLocalRates({ committed: 0, peer: 0 });
    }
  }

  return <>
    <Hero title={output?.name ?? "Комната загрузки"}/>
    {disconnected && <p data-testid="coordinator-offline">Связь с координатором прервана. Выполняется переподключение.</p>}
    <Flow room={room} participant={participant} local={progress} localError={error || sourceError} routes={routes} offline={disconnected}
      status={status} aggregate={formatRate(aggregate)}>{children}</Flow>
    <div className="columns">
    <section className="configFile">
      <h2>Источник и файл сохранения</h2>
      <form onSubmit={start}>
        <label>Прямая ссылка на файл
          <input name="source" type="url" required autoComplete="off" value={source}
            onChange={event => { setSource(event.target.value); if (!busy) setEstimate(undefined); }}
            disabled={estimating || (busy && !replaceSource) || !!result || disconnected}/>
          <small>Личная ссылка используется в этом браузере.</small>
        </label>
        <div>
          <button type="button" onClick={pickOutput} disabled={estimating || busy || !!result || disconnected}>Выбрать файл…</button>
          {output && <span className="picked-file">{output.name}</span>}
        </div>
        {!busy && !result && <button type="button" disabled={!output || !source || estimating || disconnected}
          onClick={() => void checkSpace()}>{estimating ? "Оценка места…" : "Проверить место"}</button>}
        {!busy && !result && estimate && <SpacePreview estimate={estimate}/>}
        {waitingForA && <p>Ожидание проверки источника участником A.</p>}
        <button className="primary" disabled={!output || (!estimate && !busy) || estimating ||
          (busy && !replaceSource) || !!result || waitingForA || disconnected}>
          {replaceSource ? "Проверить новую ссылку" : "Начать загрузку"}
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
      {sourceError && <p role="alert">{sourceError}</p>}
      {blockErrors.map(({ start, end }) => <p role="alert" key={start} data-testid="block-integrity-error"
        data-start={start} data-end={end} data-attempts={2}>
        Failed · SHA-256 блока {start}–{end} не совпал дважды. Автоматические запросы прекращены.
      </p>)}

      {job && <p data-testid="http-assignment" data-first-block={job.firstBlock} data-end-block={job.endBlock}>
        HTTP · блоки {job.firstBlock}–{job.endBlock - 1}{job.stopRequested && " · передача остатка"}
      </p>}
      <CopyDiagnostics ids={session.diagnostics} stage={stage} disconnected={disconnected}
        code={resultLabel === "Failed" ? "PEER_DIGEST_MISMATCH" : errorCode}/>
    </section>
    {count > 0 && <div className="result">
      <p>HTTP комнаты · <span data-testid="room-http-speed" data-rate={aggregate}>{formatRate(aggregate)}</span>
        {" · "}P2P входящая · <span data-testid="incoming-p2p-speed" data-rate={localRates.peer}>{formatRate(localRates.peer)}</span></p>
      <p data-testid="copy-eta" data-seconds={eta ?? undefined}>{result ? "Копия готова" : remaining === 0 && busy
        ? "Проверка и сохранение копии" : eta === null ? "Ожидание оценки времени" : `До готовности копии · ≈ ${formatEta(eta)}`}</p>
      <details className="downloadDetails">
        <summary>Подробности загрузки</summary>
        <section className="mapcard">
          <div className="cardtop">
            <div className="inline">
              <h2>Карта блоков</h2>
              <button type="button" className="mapHelp" popoverTarget="blockHelp" aria-label="Как читать карту блоков">?</button>
            </div>
            <span className="counter">{checkpoints.size} / {count}</span>
          </div>
          <div id="blockHelp" popover="auto">
            <strong>Как читать карту блоков</strong>
            <p>Каждый квадрат — часть вашего файла. Блоки идут слева направо, строка за строкой. Счётчик показывает, сколько блоков проверено и записано из общего числа.</p>
            <p>Синие блоки скачаны с сервера по HTTP, фиолетовые получены от участников по P2P. Серые ещё ожидают записи.</p>
            <p>Когда все блоки на месте, браузер проверяет SHA-256 и сохраняет файл. Дождитесь сообщения «Файл сохранён».</p>
            <button type="button" popoverTarget="blockHelp" popoverTargetAction="hide">Понятно</button>
          </div>
          <div className="cells" aria-label="Источники блоков">
            {Array.from({ length: Math.min(count - firstVisibleBlock, 256) }, (_, position) => {
              const index = firstVisibleBlock + position;
              const label = checkpoints.get(index)?.source ?? "Ожидает";
              return <span key={index} className={`cell s${label === "HTTP" ? 0 : label === "P2P" ? 1 : 2}`}
                title={`Блок ${index} · ${label}`}/>;
            })}
          </div>
          <div className="legend">{["HTTP", "P2P", "Ожидает"].map((label, index) =>
            <span key={label}><i className={`s${index}`}/>{label}</span>)}</div>
          {count > 256 && <div>
            <button type="button" disabled={mapPage === 0} onClick={() => setMapPage(mapPage - 1)}>Предыдущие блоки</button>
            <span> Блоки {firstVisibleBlock}–{Math.min(count, firstVisibleBlock + 256) - 1} </span>
            <button type="button" disabled={firstVisibleBlock + 256 >= count} onClick={() => setMapPage(mapPage + 1)}>Следующие блоки</button>
          </div>}
          <progress aria-label="Сохранённые блоки" value={checkpoints.size} max={count}/>
        </section>
        {receipts.length > 0 && <section className="panel result">
          <h2>Получено через DataChannel</h2>
          <ul className="receipts">{receipts.map(entry => <li key={entry.index} data-testid="peer-receipt"
            data-block={entry.index} data-start={entry.start} data-end={entry.end} data-sha256={entry.sha256} data-peer={entry.peer}
            data-local-candidate={entry.route?.local} data-remote-candidate={entry.route?.remote}
            data-protocol={entry.route?.protocol} data-relay-protocol={entry.route?.relayProtocol ?? undefined}>
            Блок {entry.index} · байты {entry.start}–{entry.end} · {entry.route ? routeName(entry.route) : "WebRTC"}
          </li>)}</ul>
        </section>}
      </details>
    </div>}
    </div>
    {result && <section className="panel result">
      <h2>{resultLabel}</h2>
      {room.reference && <p>SHA-256 сохранённого файла совпадает с эталоном.</p>}
      {resultLabel === "Failed" ? <p>SHA-256 копий участников различается.</p> : peersWithDigest.length > 0 &&
        <p>SHA-256 вашей копии совпадает с SHA-256 у {peersWithDigest.map(other => other.name).join(", ")}.</p>}
      <code className="digest" data-testid="file-digest">{result.digest}</code>
    </section>}
  </>;
}
