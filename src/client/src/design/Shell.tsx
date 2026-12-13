import { useEffect, useRef, useState } from "react";
import { icon } from "./icons";
import { displayEngine } from "./display";
import { mountWave } from "./wave";

export function Icon({ name }: { name: string }) {
  return <i className="glyph" aria-hidden="true" dangerouslySetInnerHTML={{ __html: icon(name) }} />;
}
export function home() {
  location.assign(location.pathname);
}
export function go(id: string) {
  const section = document.getElementById(id);
  section?.querySelector("h2")?.focus({ preventScroll: true });
  section?.scrollIntoView({
    behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
  });
}
export function Brand() {
  return (
    <button className="brand" onClick={home} aria-label="SwarmDownload, в начало">
      <svg viewBox="0 0 36 36" aria-hidden="true">
        <path
          d="M3 9 15 21Q18 24 21 21L33 9M6 19l9 9q3 3 6 0l9-9M12 5l6 6 6-6"
          fill="none"
          stroke="currentColor"
          strokeWidth="4"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      </svg>
      <span>SwarmDownload</span>
    </button>
  );
}
export function LightControls() {
  const [day, setDay] = useState(false);
  return (
    <>
      <button className="hdrKey" data-display aria-haspopup="dialog" aria-controls="displayDialog">
        HDR
      </button>
      <button
        className="round"
        id="day"
        title={day ? "Тёмная тема" : "Светлая тема"}
        onClick={() => {
          document.documentElement.dataset.theme = day ? "dark" : "light";
          setDay(!day);
          window.dispatchEvent(new Event("displaychange"));
        }}
      >
        <Icon name={day ? "moon" : "sun"} />
      </button>
    </>
  );
}

export function Header() {
  return (
    <header className="frame">
      <Brand />
      <div className="links">
        <button className="plain" onClick={home}>
          В начало
        </button>
        <LightControls />
      </div>
    </header>
  );
}

export function Hero({ title }: { title: string }) {
  const wave = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    if (wave.current) return mountWave(wave.current);
  }, []);
  return (
    <section className="hero frame">
      <canvas id="art" ref={wave} aria-hidden="true" />
      <div id="room">
        <div className="headline">
          <button className="round" onClick={home} aria-label="На главную">
            <Icon name="back" />
          </button>
          <h1 title={title}>{title}</h1>
        </div>
      </div>
    </section>
  );
}

export function Footer({ landing, room }: { landing?: boolean; room?: boolean }) {
  const help = useRef<HTMLDialogElement>(null);
  const [privacy, setPrivacy] = useState(false);
  function openHelp(showPrivacy: boolean) {
    setPrivacy(showPrivacy);
    help.current?.showModal();
  }
  useEffect(() => {
    displayEngine.start();
  }, []);
  return (
    <>
      <footer id="bottom">
        <div className="footContent">
          <div className="footMain">
            <div className="footBrand">
              <Brand />
              <p>Совместная загрузка файлов прямо в браузере.</p>
              <svg className="threads" viewBox="0 0 310 50" aria-hidden="true">
                {["ice", "coral", "gold"].map((tone, i) =>
                  Array.from({ length: 12 }, (_, k) => (
                    <path
                      key={k}
                      d={"M0 25 Q70 " + ((i - 1) * 35 + k * 2) + " 155 25 T310 25"}
                      fill="none"
                      stroke={"var(--" + tone + ")"}
                      strokeOpacity=".42"
                      strokeWidth=".6"
                    />
                  )),
                )}
              </svg>
            </div>
            <nav className="footList">
              <h3>SwarmDownload</h3>
              {room ? (
                <>
                  <button onClick={() => go("diagram")}>Ход загрузки</button>
                  <button onClick={() => document.getElementById("quick")?.click()}>Настройки сессии</button>
                </>
              ) : (
                <>
                  <button onClick={() => location.assign("./demo.html")}>Запустить демо</button>
                  <button onClick={() => location.assign("?create")}>Своя ссылка</button>
                </>
              )}
            </nav>
            <nav className="footList">
              <h3>Помощь</h3>
              {landing && (
                <>
                  <button onClick={() => go("how")}>Как это работает</button>
                  <button onClick={() => go("faq")}>Вопросы</button>
                </>
              )}
              <button onClick={() => openHelp(false)}>Горячие клавиши</button>
            </nav>
            <nav className="footList">
              <h3>Информация</h3>
              <button onClick={() => openHelp(true)}>Конфиденциальность</button>
              <a target="_blank" rel="noreferrer" href="?status">
                Состояние сервиса ↗
              </a>
            </nav>
            <button className="up round" aria-label="Наверх" onClick={() => window.scrollTo(0, 0)}>
              <Icon name="arrUp" />
            </button>
          </div>
          <div className="footBase">
            <span>© 2026 SwarmDownload</span>
            <div className="footRange">
              <div className="rangeSwitch" role="group" aria-label="Режим экрана">
                <button data-range="auto" aria-pressed="true">
                  Авто
                </button>
                <button data-range="sdr" aria-pressed="false">
                  SDR
                </button>
                <button data-range="hdr" aria-pressed="false">
                  HDR
                </button>
              </div>
              <button data-display aria-haspopup="dialog" aria-controls="displayDialog">
                <Icon name="adjust" />
                <span id="footOutput">SDR · sRGB</span>
              </button>
            </div>
            <span className="inline">
              <Icon name="offline" />
              WebRTC · OPFS
            </span>
          </div>
        </div>
      </footer>
      <dialog ref={help}>
        {!privacy ? (
          <>
            <h2>Горячие клавиши</h2>
            <p>
              Tab — следующее действие, Enter — выбрать, Esc — закрыть окно или снять выделение. В комнате 1
              показывает все копии, 2 — вашу.
            </p>
          </>
        ) : (
          <>
            <h2>Конфиденциальность</h2>
            <p>
              Личная ссылка используется в вашем браузере. В приглашении есть только идентификатор комнаты.
              Передавайте его тем, кому доверяете.
            </p>
            <p>
              Копии блоков остаются в хранилище браузера для восстановления. Режим и интенсивность HDR сохраняются в
              cookie на год.
            </p>
          </>
        )}
        <button className="btn primary" onClick={() => help.current?.close()}>
          Понятно
        </button>
      </dialog>
      <dialog
        id="displayDialog"
        onClick={(e) => {
          if ((e.target as Element).closest(".close")) e.currentTarget.close();
        }}
        aria-labelledby="rangeTitle"
      >
        <div className="row">
          <h2 id="rangeTitle">Свет и цвет</h2>
          <button className="round close" aria-label="Закрыть">
            <Icon name="close" />
          </button>
        </div>
        <div className="rangeSwitch" role="group" aria-label="Режим экрана">
          <button data-range="auto" aria-pressed="true">
            Авто
          </button>
          <button data-range="sdr" aria-pressed="false">
            SDR
          </button>
          <button data-range="hdr" aria-pressed="false">
            HDR
          </button>
        </div>
        <div className="rangeStatus">
          <b id="rangeNow"></b>
          <span id="capability"></span>
        </div>
        <p id="rangeInfo" aria-live="polite"></p>
        <div className="gainLine">
          <label htmlFor="hdrLevel">Интенсивность HDR</label>
          <span id="levelValue"></span>
        </div>
        <input
          type="range"
          min="10"
          max="100"
          step="5"
          defaultValue="65"
          id="hdrLevel"
          aria-describedby="rangeAbout"
        />
        <p id="rangeAbout">
          HDR подсвечивает узлы, сигналы, волну и частицы в полосах. Display P3 расширяет палитру сети, волны и
          загрузок на совместимых экранах. Текст и фон остаются в SDR.
        </p>
        <p id="saveWarning" hidden>
          Браузер заблокировал сохранение. Выбор действует до закрытия страницы.
        </p>
        <button className="btn primary close">Готово</button>
      </dialog>
    </>
  );
}
