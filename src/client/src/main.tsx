import { useEffect, useRef, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { Download, invitation, readInvitation } from "./Download";
import { ServiceStatus } from "./ServiceStatus";
import type { Route } from "./room/PeerConnection";
import { displayError, RoomConnection, type RoomSnapshot } from "./room/RoomConnection";
import { Landing } from "./design/Landing";
import { Footer, Header, Hero } from "./design/Shell";
import "./design/hdr.css";
import "./style.css";

function App() {
  const [invite] = useState(readInvitation);
  const [room, setRoom] = useState<RoomSnapshot>();
  const [participantId, setParticipantId] = useState("");
  const [routes, setRoutes] = useState(new Map<string, Route>());
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [disconnected, setDisconnected] = useState(false);
  const [copied, setCopied] = useState(false);
  const session = useRef<RoomConnection | null>(null);
  const participant = room?.participants.find(member => member.id === participantId);
  const invalid = !!location.hash && !invite;
  const title = room ? "Комната загрузки" : invalid ? "Приглашение недействительно" :
    invite ? "Вход в комнату" : "Создание комнаты";

  useEffect(() => {
    const navigate = () => location.reload();
    window.addEventListener("hashchange", navigate);
    return () => {
      window.removeEventListener("hashchange", navigate);
      session.current?.close();
    };
  }, []);

  async function enter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const name = String(fields.get("name") ?? "");
    const connection = new RoomConnection({
      room: (next, id) => { setParticipantId(id); setRoom(next); },
      route: (id, route) => setRoutes(previous => {
        const next = new Map(previous);
        if (route) next.set(id, route);
        else next.delete(id);
        return next;
      }),
      transport: connected => setDisconnected(!connected)
    });
    session.current = connection;
    setBusy(true);
    setError("");
    try {
      await connection.enter(invite ? { name, invitation: invite } : {
        name, key: String(fields.get("key") ?? ""), reference: String(fields.get("reference") || "") || null
      });
    } catch (failure) {
      setError(displayError(failure));
      connection.close();
      session.current = null;
    } finally {
      const key = form.elements.namedItem("key") as HTMLInputElement | null;
      if (key) key.value = "";
      setBusy(false);
    }
  }

  async function copyInvite(id: string) {
    try {
      await navigator.clipboard.writeText(invitation(id));
      setCopied(true);
    } catch {
      setError("Выделите ссылку для копирования.");
    }
  }

  if (!invite && !invalid && location.search !== "?create") return <Landing/>;
  return <>
    <div id="app">
      <Header/>
      <main className="frame workspace">
        {error && <p role="alert">{error}</p>}
        {room && participant && session.current ?
          <Download session={session.current} room={room} participant={participant} disconnected={disconnected} routes={routes}>
            <section className="invite">
              <h2>Приглашение</h2>
              <input aria-label="Ссылка-приглашение" readOnly value={invitation(room.id)} onFocus={event => event.target.select()}/>
              <button type="button" onClick={() => void copyInvite(room.id)}>{copied ? "Скопировано" : "Копировать"}</button>
            </section>
          </Download> : <>
          <Hero title={title}/>
          {invalid ? <p>Попросите владельца прислать полную ссылку.</p> :
          <section className="entry">
            <p>{invite ? "Выберите имя, которое увидят участники." : "Для создания нужен ключ владельца. Ссылку на файл вы вставите в комнате."}</p>
            <form onSubmit={enter}>
              <label>Отображаемое имя<input name="name" autoComplete="off" required maxLength={48}/></label>
              {!invite && <>
                <label>Ключ владельца<input name="key" type="password" autoComplete="off" required/></label>
                <label>SHA-256 издателя <small>необязательно</small>
                  <input name="reference" pattern="[0-9a-fA-F]{64}" title="64 шестнадцатеричных символа" autoComplete="off"/>
                </label>
              </>}
              <button className="primary" disabled={busy}>{invite ? "Войти в комнату" : "Создать комнату"}</button>
            </form>
          </section>}
        </>}
      </main>
    </div>
    <Footer room={!!room}/>
  </>;
}

createRoot(document.getElementById("root")!).render(
  location.search === "?status" ? <main className="frame"><h1>SwarmDownload</h1><ServiceStatus/></main> : <App/>
);
