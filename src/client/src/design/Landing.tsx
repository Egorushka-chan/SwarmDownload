import { createPortal } from "react-dom";
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { Brand, Footer, go, Icon, LightControls } from "./Shell";
import { mountNetwork } from "./network";
import { explain } from "./steps";

function Profile() {
  const [open, setOpen] = useState(false);
  const [action, setAction] = useState("");
  const area = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    function outside(e: Event) {
      if (!area.current?.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, []);
  return (
    <div
      className="identityNav"
      ref={area}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false);
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          setOpen(false);
          trigger.current?.focus();
        }
      }}
    >
      <button
        id="profile"
        ref={trigger}
        aria-expanded={open}
        aria-controls="profileList"
        aria-label="Профиль"
        onClick={() => setOpen(!open)}
      >
        <Icon name="user" />
        <span>Профиль</span>
        <Icon name="chevron" />
      </button>
      <div id="profileList" hidden={!open}>
        {["Войти", "Зарегистрироваться"].map((label, i) => (
          <button
            key={label}
            onClick={() => {
              setAction(i ? "Регистрация" : "Вход в профиль");
              setOpen(false);
              trigger.current?.focus();
              dialog.current?.showModal();
            }}
          >
            <Icon name={i ? "createUser" : "inDoor"} />
            {label}
          </button>
        ))}
      </div>
      {createPortal(<dialog ref={dialog} aria-labelledby="accountTitle">
        <h2 id="accountTitle">{action}</h2>
        <p>Эта функция появится позже. Для входа в комнату и запуска демо аккаунт не нужен.</p>
        <button className="btn primary" onClick={() => dialog.current?.close()}>
          Понятно
        </button>
      </dialog>, document.body)}
    </div>
  );
}

export function Landing() {
  const scene = useRef<HTMLDivElement>(null);
  const graph = useRef<ReturnType<typeof mountNetwork>>(null);
  const [playing, setPlaying] = useState(true);
  const [available, setAvailable] = useState(true);
  const [step, setStep] = useState(0);
  useEffect(() => {
    try {
      graph.current = mountNetwork(scene.current, setPlaying);
    } catch {
      setAvailable(false);
    }
    return () => graph.current?.dispose();
  }, []);
  return (
    <>
      <div id="site" className={playing ? "" : "still"} data-look="1">
        <div id="poster">
          <header className="mast pad">
            <Brand />
            <nav aria-label="О сервисе">
              <button data-go="how" aria-label="Как это работает" onClick={() => go("how")}>
                Как это работает
              </button>
              <button data-go="faq" onClick={() => go("faq")}>
                Вопросы
              </button>
              <Profile />
              <LightControls />
            </nav>
          </header>
          <div id="lead" className="pad">
            <div id="scene" hidden={!available} ref={scene}>
              <canvas id="field" aria-hidden="true"></canvas>

              <div id="peaks" role="group" aria-label="Подсветить связи участника">
                <button
                  title="Связи вашей копии"
                  style={{ "--node": "var(--ice)" } as CSSProperties}
                  aria-pressed="false"
                >
                  <i></i>
                  <span>Вы</span>
                </button>
                <button
                  title="Связи Анны"
                  style={{ "--node": "var(--coral)" } as CSSProperties}
                  aria-pressed="false"
                >
                  <i></i>
                  <span>Анна</span>
                </button>
                <button
                  title="Связи Марка"
                  style={{ "--node": "var(--gold)" } as CSSProperties}
                  aria-pressed="false"
                >
                  <i></i>
                  <span>Марк</span>
                </button>
              </div>
            </div>
            <div id="pitch">
              <div className="copy" data-for="1">
                <h1 tabIndex={-1}>
                  Скачивайте
                  <br />
                  <em>вместе.</em>
                </h1>
                <p>
                  SwarmDownload распределяет загрузку между участниками. Каждый скачивает часть файла и делится ею с
                  остальными прямо в&nbsp;браузере.
                </p>
              </div>
              <div className="calls">
                <button className="btn primary" onClick={() => location.assign("./demo.html")}>
                  <Icon name="play" />
                  Запустить демо
                </button>
                <button className="btn own" onClick={() => location.assign("?create")}>
                  <Icon name="link" />
                  Своя ссылка
                </button>
              </div>
            </div>
          </div>
          <div className="deck pad">
            <span className="inline howHint" hidden={!available}>
              <Icon name="cursor" />
              <span className="mouse">
                {playing
                  ? "Наведите курсор на сеть и кликните, чтобы отправить сигналы"
                  : "Выберите участника на схеме"}
              </span>
              <span className="touch">
                {playing ? "Коснитесь сети для запуска" : "Выберите участника на схеме"}
              </span>
            </span>
            <div className="tools">
              <span className="inline">
                <Icon name="offline" />
                Без регистрации
              </span>
              <button
                id="freeze"
                hidden={!available}
                className="round"
                aria-label={playing ? "Остановить анимацию" : "Включить анимацию"}
                onClick={() => graph.current?.toggle()}
              >
                <Icon name={playing ? "pause" : "play"} />
              </button>
              <button
                className="round"
                data-go="how"
                onClick={() => go("how")}
                aria-label="Ниже — как это работает"
              >
                <Icon name="arrDown" />
              </button>
            </div>
          </div>
        </div>
        <main className="pad chapters">
          <section id="how">
            <h2 tabIndex={-1}>
              Как это <em>работает</em>
            </h2>
            <div className="walk">
              <div id="steps" role="group" aria-label="Этапы загрузки">
                <button aria-pressed={step == 0} onClick={() => setStep(0)}>
                  <span>01</span>
                  <strong>Получение частей</strong>
                  <small>
                    У каждого своя ссылка на один и тот же файл. Сервер передаёт участникам разные блоки по HTTP.
                  </small>
                </button>
                <button aria-pressed={step == 1} onClick={() => setStep(1)}>
                  <span>02</span>
                  <strong>Обмен в комнате</strong>
                  <small>
                    Браузеры передают друг другу уже полученные блоки по P2P. В каждой копии блок учитывается только
                    один раз.
                  </small>
                </button>
                <button aria-pressed={step == 2} onClick={() => setStep(2)}>
                  <span>03</span>
                  <strong>Сборка и проверка</strong>
                  <small>
                    Когда все блоки на месте, браузер собирает и проверяет файл. У каждого участника остаётся своя
                    полная копия.
                  </small>
                </button>
              </div>
              <div id="exhibit">
                <svg
                  dangerouslySetInnerHTML={{ __html: explain(step) }}
                  id="map"
                  viewBox="0 0 640 345"
                  aria-hidden="true"
                ></svg>
              </div>
            </div>
            <div className="walkEnd">
              <button className="btn primary" onClick={() => location.assign("./demo.html")}>
                <Icon name="play" />
                Запустить демо
              </button>
              <span>Симуляция в браузере. Данные не отправляются, файл не скачивается.</span>
            </div>
          </section>
          <section id="faq">
            <h2 tabIndex={-1}>Вопросы</h2>
            <div className="qs">
              <details>
                <summary>Чем это отличается от обычной загрузки?</summary>
                <p>
                  При обычной загрузке каждый получает весь файл с сервера. В комнате часть блоков приходит напрямую
                  от других участников. Скорость зависит и от сервера, и от соединения между участниками.
                </p>
              </details>
              <details>
                <summary>Другие участники увидят мою ссылку?</summary>
                <p>
                  Нет. Каждый вставляет собственную ссылку в комнате. Приглашение содержит только идентификатор
                  комнаты.
                </p>
                <button className="textLink" onClick={() => location.assign("?create")}>
                  Создать комнату ↗
                </button>
              </details>
              <details>
                <summary>Что произойдёт, если кто-то выйдет?</summary>
                <p>
                  В демо уже полученные блоки остаются у участников. Остальные блоки они получают с сервера или друг
                  от друга. Попробуйте убрать участника во время загрузки.
                </p>
              </details>
              <details>
                <summary>Что показывают цвета в комнате?</summary>
                <p>
                  У каждого участника свой цвет. В полосе загрузки синий означает блоки с сервера, фиолетовый — от
                  других участников. Выберите имя, чтобы увидеть активные передачи и цветные следы уже доставленных
                  блоков.
                </p>
              </details>
            </div>
          </section>
        </main>
      </div>
      <span className="sr" id="status" aria-live="polite" />
      <Footer landing />
    </>
  );
}
