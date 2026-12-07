import { useEffect, useState } from "react";

export function ServiceStatus() {
  const [status, setStatus] = useState("Проверяем соединение с сервером…");

  useEffect(() => {
    const controller = new AbortController();
    async function check() {
      try {
        const response = await fetch("/health/live", { signal: controller.signal, cache: "no-store" });
        const healthy = response.ok && (await response.text()) === "Healthy";
        setStatus(healthy ? "Сервер доступен" : "Сервер недоступен");
      } catch {
        if (!controller.signal.aborted) setStatus("Сервер недоступен");
      }
    }
    void check();
    return () => controller.abort();
  }, []);

  return <p role="status">{status}</p>;
}
