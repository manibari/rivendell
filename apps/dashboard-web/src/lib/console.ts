export type EventRow = {
  at: string; gate: number; who: string; model: string; note: string;
  result: "pass" | "fail" | "open" | "sent"; elapsed_minutes?: number | null;
};

export const states = {
  處理中: "在做", 排隊: "在等", 卡住: "卡住", 等你: "等你", 暫緩: "暫緩",
};

export type Card = {
  number: number; id: string; title: string; zh: string; url: string;
  gate: number; state19: keyof typeof states; why: string; round19: number;
  person: string | null; model: string | null; team: string | null;
  branch: string | null; pr: { number: number; url: string; branch: string } | null;
  created_at: string | null; last?: EventRow | null;
  time: {
    open_minutes: number | null; here_minutes: number | null;
    longest: { gate: number; minutes: number } | null;
  };
};

export type Closed = Pick<Card, "number" | "id" | "title" | "url"> & { closed_at: string };
export type Detail = (Card | (Closed & { gate: 19; open_minutes: number | null })) & { history: EventRow[]; read_at: string };
export type Board = {
  project: string; read_at: string; live_version: string | null; main_version: string | null;
  opened_7d: number | null; done_7d: number | null; closed_7d: number | null;
  sources: Record<string, { ok: boolean }>; cards: Card[]; closed: Closed[] | null;
};

export const parts = [
  { slug: "need", name: "一、需求", unit: "一張一張", gates: [1, 2, 3] },
  { slug: "prepare", name: "二、準備", unit: "一張一張", gates: [4, 5, 6] },
  { slug: "build", name: "三、開發", unit: "一張一張，同組共用 branch", gates: [7, 8, 9, 10, 11] },
  { slug: "merge", name: "四、合併", unit: "整個 branch", gates: [12, 13, 14] },
  { slug: "live", name: "五、上線", unit: "整個版本", gates: [15, 16, 17, 18, 19] },
];
export type Part = typeof parts[number];

export const gates = [
  ["釐清需求", "需求助理", "你同意它的理解", "繼續問你"],
  ["開票", "需求助理", "有驗收條件", "補寫"],
  ["審票", "審票員", "五題都過", "回 2 開票"],
  ["系統設計", "開發", "寫明動哪些資料、誰能看", "回 2 開票"],
  ["看畫面", "你", "你說可以", "回 4 重畫"],
  ["派工", "調度程式", "排進一組的 branch", "等有空的組"],
  ["寫程式", "開發", "改好並提交", "重做"],
  ["測試", "開發", "測試全過", "同一個人繼續改"],
  ["互審", "別家模型", "每一點都過", "回 6 派工，排最前面"],
  ["逐條驗收", "組內 QA", "每條都有證據", "回 6 派工，排最前面"],
  ["等同組的票", "調度程式", "整個 branch 都驗收過", "繼續等"],
  ["合併前測試", "調度程式", "跟最新的 main 一起測過", "回 6 派工，排最前面"],
  ["合併", "調度程式", "進 main", "回 12 再測"],
  ["整體 QA", "整體 QA", "整個系統沒壞", "撤回，回 6 派工"],
  ["出版本", "調度程式", "有版本號", "重做"],
  ["部署", "調度程式", "部署成功", "退回舊版"],
  ["上線檢查", "調度程式", "網站正常、版本對", "退回舊版"],
  ["上線後 QA", "整體 QA", "在正式站每張票走過一遍", "嚴重就退版，回 6 派工"],
  ["結案", "調度程式", "關票，再看一天錯誤", "—"],
].map(([name, who, pass, fail], index) => ({
  name, who, pass, fail, number: index + 1,
  manual: [6, 10, 14, 16, 17, 18].includes(index + 1),
}));

export function duration(minutes: number | null) {
  if (minutes == null) return "沒有紀錄";
  if (minutes < 1) return "不到 1 分鐘";
  if (minutes < 60) return `${minutes} 分鐘`;
  if (minutes < 2880) return `${Math.round(minutes / 60)} 小時`;
  return `${Math.round(minutes / 1440)} 天`;
}

const taipei = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Taipei", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

export function localTime(at: string) {
  const parts = Object.fromEntries(taipei.formatToParts(new Date(at)).map(p => [p.type, p.value]));
  return `${parts.month}/${parts.day} ${parts.hour}:${parts.minute}`;
}

export function resultText(row: EventRow) {
  return row.result === "pass" ? "過了" : row.result === "fail" ? "沒過" : "送出";
}

export function versions(board: Board) {
  return [
    board.main_version && `main ${board.main_version}`,
    board.live_version && `線上 ${board.live_version}`,
  ].filter(Boolean);
}

const sourceNames: Record<string, string> = {
  issues: "GitHub 的票", cards: "GitHub 留言和合併請求", court: "專案設定",
  git: "本機提交紀錄", code_runs: "程式執行紀錄", runner: "調度紀錄",
  worktrees: "工作目錄", activity: "工作階段", release: "GitHub 發布紀錄",
  deployment: "GitHub 部署紀錄", weekly: "GitHub 本週統計",
};

export function warnings(board: Board) {
  return Object.entries(board.sources).filter(([key, source]) => key !== "closed" && !source.ok).map(([key]) =>
    "讀不到 " + (sourceNames[key] ?? "專案紀錄") +
    (["release", "deployment", "weekly", "issues", "court"].includes(key) ? "" : "，關卡可能不準"));
}

const rank = { 等你: 0, 處理中: 1, 卡住: 2, 排隊: 3, 暫緩: 4 };

export function priority(card: Card) {
  return rank[card.state19] * 2 + (card.why.includes("退回重做") ? 0 : 1);
}

export type Need = { id: string; started_at: string | null; status: string };
export type TalkTarget = { issue: number } | { need: string };
export class DashboardRequired extends Error {
  constructor(readonly origin: string) {
    super("請在這台電腦上開啟對話");
  }
}

export async function consoleRequest<T>(path: string, body?: object, signal?: AbortSignal): Promise<T> {
  const response = await fetch("/api/console/" + path, {
    method: body ? "POST" : "GET", cache: "no-store",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body), signal: signal ?? AbortSignal.timeout(15000),
  });
  if (response.status === 403) {
    const { dashboard } = await response.json();
    if (dashboard) throw new DashboardRequired(dashboard);
  }
  if (!response.ok) throw new Error("無法完成要求");
  return response.json();
}
