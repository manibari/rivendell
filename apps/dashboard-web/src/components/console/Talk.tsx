import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { consoleRequest, DashboardRequired, TalkTarget } from "@/lib/console";

const messages = {
  checking: "正在確認對話狀態",
  approval: "請在新分頁確認專案啟動設定",
  connected: "已連線",
  login: "請登入終端機",
  ended: "Claude Code 已經停了",
  lost: "連線斷了，正在確認 Claude Code 還在不在",
  offline: "連不到這台 Mac，不知道還在不在跑",
  denied: "無法開啟這個對話",
};
type State = keyof typeof messages;
type Props = {
  project: string;
  target: TalkTarget;
  title: string;
  onClose: () => void;
  onChange?: () => void;
};

export function WrongHost({ origin }: { origin: string }) {
  const url = new URL(origin);
  url.pathname = location.pathname;
  url.search = location.search;
  url.hash = location.hash;
  return <div role="alert">
    <p>對話只能在這台電腦上，用 {url.hostname} 開啟</p>
    <p>其他裝置無法開啟對話。第一次要重新登入。</p>
    <a className="inline-flex min-h-11 items-center underline" href={url.href}>在 {url.hostname} 開啟這一頁</a>
  </div>;
}

async function getLink(project: string, target: TalkTarget, signal?: AbortSignal) {
  const result = await consoleRequest<{ url: string; link: string }>(
    "terminal/link", { project, ...target }, signal);
  const url = new URL("/open", result.url);
  url.searchParams.set("link", result.link);
  return url;
}

export function Talk({ project, target, title, onClose, onChange }: Props) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [url, setUrl] = useState<URL>();
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<State>("checking");
  const [wrong, setWrong] = useState("");
  const [tabError, setTabError] = useState(false);
  const [opening, setOpening] = useState(false);
  const key = "issue" in target ? target.issue : target.need;

  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
    const timer = window.setTimeout(() => {
      getLink(project, typeof key === "number" ? { issue: key } : { need: key }, signal)
        .then(value => {
          if (!controller.signal.aborted) setUrl(value);
        }).catch(error => {
          if (controller.signal.aborted) return;
          if (error instanceof DashboardRequired) setWrong(error.origin);
          setState(signal.aborted || error instanceof TypeError ? "offline" : "denied");
        });
    }, 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [key, project, attempt]);

  useLayoutEffect(() => {
    if (!url) return;
    const current = frame.current;
    current?.closest("section")?.scrollIntoView({ block: "start", behavior: "instant" });
    current?.focus({ preventScroll: true });
  }, [url]);

  useLayoutEffect(() => {
    if (!url) return;
    let timeout = window.setTimeout(() => setState("offline"), 20000);
    function receive(event: MessageEvent) {
      if (event.origin !== url?.origin || !frame.current || event.source !== frame.current.contentWindow) return;
      const data = event.data;
      if (data?.type !== "state" || typeof data.state !== "string" || !Object.hasOwn(messages, data.state)) return;
      clearTimeout(timeout);
      if (data.state === "checking") timeout = window.setTimeout(() => setState("offline"), 20000);
      setState(data.state);
      if (["connected", "ended", "lost", "login"].includes(data.state)) onChange?.();
    }
    window.addEventListener("message", receive);
    return () => {
      clearTimeout(timeout);
      window.removeEventListener("message", receive);
    };
  }, [url, onChange]);

  async function openTab() {
    setOpening(true);
    setTabError(false);
    try {
      const next = await getLink(project, target);
      window.open(next.href, "_blank", "noopener,noreferrer");
    } catch {
      setTabError(true);
    } finally {
      setOpening(false);
    }
  }

  function retry() {
    setUrl(undefined);
    setState("checking");
    setAttempt(value => value + 1);
  }

  return <section aria-label={title} className="min-w-0 overflow-hidden rounded-xl bg-[#141917] text-sm text-white">
    <div className="flex flex-wrap items-center gap-x-1 px-2 py-1 text-xs sm:gap-x-3 sm:px-3 sm:text-sm [&_button]:min-h-11 [&_button]:min-w-11 [&_button]:underline">
      <div className="mr-auto flex min-w-0 items-center gap-2 max-sm:w-full">
        <strong className="truncate" title={title}>{title}</strong>
        <span className="shrink-0" role="status">{messages[state]}</span>
      </div>
      {wrong ? <WrongHost origin={wrong} /> : <>
        {(state === "login" || state === "offline" || state === "denied") &&
          <button onClick={retry}>重新開啟對話</button>}
        <button disabled={opening} onClick={openTab}>
          {state === "approval" ? "在新分頁確認" : "在新分頁開啟"}
        </button>
        {tabError && <span role="alert">無法開啟新分頁</span>}
      </>}
      <button onClick={onClose}>收起</button>
    </div>
    {url && <iframe ref={frame} title={title} src={url.href}
      className="block w-full border-0" style={{ height: "min(70dvh, 640px)" }}
      allow={`clipboard-read ${url.origin}; clipboard-write ${url.origin}`}
      referrerPolicy="no-referrer" />}
  </section>;
}
