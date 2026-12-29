"use client";

import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState, useCallback, useRef, useSyncExternalStore } from "react";
import {
  LayoutDashboard,
  FolderOpen,
  Bot,
  Coins,
  Sparkles,
  Wheat,
  Network,
  Workflow,
  Library,
  Activity,
  HardDrive,
  Thermometer,
  GitCompare,
  CalendarClock,
  FileWarning,
  GitBranch,
  ChevronRight,
  ChevronDown,
  UserRound,
  Menu,
  X,
  LogOut,
} from "lucide-react";
import { apiFetch, type AgentsData } from "@/lib/api";
import Logo from "./Logo";

type NavNode =
  | {
      // A caption that groups the rows below it; not a route, never expands.
      kind: "section";
      label: string;
    }
  | {
      kind: "link";
      href: string;
      label: string;
      icon?: typeof LayoutDashboard;
      children?: NavNode[];
    }
  | {
      kind: "header";
      label: string;
      icon?: typeof LayoutDashboard;
      children: NavNode[];
    };

const OPS_NAV: NavNode[] = [
  { kind: "link", href: "/ops", label: "總覽", icon: LayoutDashboard },
  { kind: "link", href: "/ops/live", label: "即時開發", icon: Activity },
  { kind: "link", href: "/ops/tokens", label: "Token 用量", icon: Coins },
  { kind: "link", href: "/ops/agents", label: "排程", icon: Bot },
  {
    kind: "header",
    label: "系統健康",
    icon: Activity,
    children: [
      { kind: "section", label: "硬體" },
      { kind: "link", href: "/ops/health/sensors", label: "系統監控", icon: Thermometer },
      { kind: "link", href: "/ops/health/disk", label: "磁碟容量", icon: HardDrive },
      { kind: "section", label: "軟體" },
      { kind: "link", href: "/ops/health/agents", label: "排程健康", icon: CalendarClock },
      { kind: "link", href: "/ops/health/errors", label: "最近錯誤", icon: FileWarning },
      { kind: "link", href: "/ops/health/git", label: "Git 衛生", icon: GitBranch },
      { kind: "link", href: "/ops/health/ssot", label: "SSOT 漂移", icon: GitCompare },
    ],
  },
  { kind: "link", href: "/ops/ports", label: "部署與 port", icon: Network },
  { kind: "link", href: "/ops/projects", label: "專案", icon: FolderOpen },
];

const DEV_NAV: NavNode[] = [
  { kind: "link", href: "/dev/console/rivendell", label: "主控台", icon: LayoutDashboard },
  { kind: "link", href: "/dev/usage", label: "用量", icon: Coins },
  { kind: "link", href: "/dev/health", label: "健康", icon: Activity },
  {
    kind: "header",
    label: "技能庫",
    icon: Library,
    children: [
      { kind: "link", href: "/dev/skills", label: "Skill 總覽", icon: Sparkles },
      { kind: "link", href: "/dev/skills/roles", label: "依角色看", icon: UserRound },
      { kind: "link", href: "/dev/harvest", label: "Skill Harvest", icon: Wheat },
    ],
  },
  {
    kind: "link",
    href: "/dev/workflow",
    label: "工作流程",
    icon: Workflow,
    children: [
      { kind: "link", href: "/dev/workflow/ui", label: "UI Feature" },
      { kind: "link", href: "/dev/workflow/backend", label: "Backend" },
      { kind: "link", href: "/dev/workflow/slide", label: "Slide" },
      { kind: "link", href: "/dev/workflow/maintenance", label: "Maintenance" },
    ],
  },
];

type Area = "ops" | "dev";

function readStoredArea(): Area {
  try {
    const saved = localStorage.getItem("rivendell-area");
    return saved === "dev" ? "dev" : "ops";
  } catch {
    return "ops";
  }
}

function subscribeStoredArea(onChange: () => void): () => void {
  window.addEventListener("storage", onChange);
  return () => window.removeEventListener("storage", onChange);
}

function defaultArea(): Area {
  return "ops";
}

function AreaSwitch({ area, className = "" }: { area: Area; className?: string }) {
  return (
    <div className={`flex min-w-0 rounded-md p-0.5 ${className}`} style={{ background: "var(--surface-2)" }} aria-label="中心切換">
      {(["ops", "dev"] as const).map((target) => {
        const active = area === target;
        return (
          <Link key={target} href={`/${target}`} aria-current={active ? "page" : undefined}
            className="min-w-0 flex-1 rounded-md px-1 py-1.5 text-center text-xs font-medium whitespace-nowrap transition-colors"
            style={{
              background: active ? "var(--surface)" : "transparent",
              color: active ? "var(--text)" : "var(--text-muted)",
              boxShadow: active ? "0 0 0 1px var(--border)" : "none",
            }}>
            {target === "ops" ? "管理中心" : "開發中心"}
          </Link>
        );
      })}
    </div>
  );
}

function nodeId(node: NavNode): string {
  if (node.kind === "link") return node.href;
  return `${node.kind}:${node.label}`;
}

/** Splits a node's href into pathname + query-param entries for matching.
 *  Query-aware nodes (Slide branches with ?branch=...) need to match both
 *  the pathname AND every query param they declare. */
function parseHref(href: string): {
  pathname: string;
  params: [string, string][];
} {
  const qIdx = href.indexOf("?");
  if (qIdx < 0) return { pathname: href, params: [] };
  const path = href.slice(0, qIdx);
  const params = new URLSearchParams(href.slice(qIdx + 1));
  return { pathname: path, params: Array.from(params.entries()) };
}

/** Does a node's href match the current URL (pathname + search params)? */
function nodeMatches(
  href: string,
  currentPath: string,
  currentParams: URLSearchParams,
): boolean {
  const { pathname, params } = parseHref(href);
  const pathMatch =
    pathname === "/" ? currentPath === "/" : currentPath.startsWith(pathname);
  if (!pathMatch) return false;
  for (const [k, v] of params) {
    if (currentParams.get(k) !== v) return false;
  }
  return true;
}

/** Returns the set of node ids whose subtree contains the active route. */
function ancestorsOfPath(
  nodes: NavNode[],
  pathname: string,
  searchParams: URLSearchParams,
): Set<string> {
  const out = new Set<string>();
  function visit(node: NavNode, ancestors: string[]): boolean {
    if (node.kind === "section") return false;
    const id = nodeId(node);
    const selfMatches =
      node.kind === "link" && nodeMatches(node.href, pathname, searchParams);
    let descendantMatches = false;
    if (node.kind !== "link" || node.children) {
      const children =
        node.kind === "header" ? node.children : node.children ?? [];
      for (const c of children) {
        if (visit(c, [...ancestors, id])) descendantMatches = true;
      }
    }
    if (descendantMatches) out.add(id);
    return selfMatches || descendantMatches;
  }
  for (const n of nodes) visit(n, []);
  return out;
}

interface RunningAgent {
  label: string;
  name: string;
  project: string;
  pid: number | null;
  activity: { tool: string; label: string; detail: string } | null;
}

function RunningAgentsPanel() {
  const [agents, setAgents] = useState<RunningAgent[]>([]);
  const polling = useRef(false);

  const poll = useCallback(() => {
    if (document.hidden || polling.current) return;
    polling.current = true;
    apiFetch<AgentsData>("/api/agents")
      .then((data) => {
        const running = data.agents
          .filter((a) => a.pid !== null)
          .map((a) => ({
            label: a.label,
            name: a.name,
            project: a.project,
            pid: a.pid,
            activity: a.current_activity ?? null,
          }));
        setAgents(running);
      })
      .catch(() => {})
      .finally(() => { polling.current = false; });
  }, []);

  useEffect(() => {
    poll();
    const id = setInterval(poll, 5000);
    return () => clearInterval(id);
  }, [poll]);

  if (agents.length === 0) return null;

  return (
    <div
      className="px-3 py-3"
      style={{ borderTop: "1px solid var(--border)" }}
    >
      <p
        className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider"
        style={{ color: "var(--text-subtle)" }}
      >
        <span className="relative flex h-2 w-2">
          <span
            className="absolute inline-flex h-full w-full animate-ping rounded-full opacity-60"
            style={{ background: "var(--status-ok)" }}
          />
          <span
            className="relative inline-flex h-2 w-2 rounded-full"
            style={{ background: "var(--status-ok)" }}
          />
        </span>
        執行中 ({agents.length})
      </p>
      <div className="space-y-1.5">
        {agents.map((a) => (
          <Link
            key={a.label}
            href={`/ops/agents/${encodeURIComponent(a.label)}`}
            className="block rounded-md px-2 py-1.5 transition-colors"
            style={{ color: "var(--text)" }}
            onMouseEnter={(e) =>
              (e.currentTarget.style.background = "var(--surface-2)")
            }
            onMouseLeave={(e) =>
              (e.currentTarget.style.background = "transparent")
            }
          >
            <div className="flex items-center gap-2 text-xs">
              <span
                className="h-1.5 w-1.5 shrink-0 rounded-full"
                style={{ background: "var(--status-ok)" }}
              />
              <span className="min-w-0 truncate font-medium">{a.name}</span>
              <span
                className="ml-auto shrink-0 font-mono text-[10px]"
                style={{ color: "var(--text-subtle)" }}
              >
                {a.project}
              </span>
            </div>
            {a.activity && (
              <div
                className="mt-0.5 ml-3.5 flex items-center gap-1.5 text-[10px]"
                style={{ color: "var(--text-subtle)" }}
              >
                <span style={{ color: "var(--text-muted)", fontWeight: 500 }}>
                  {a.activity.label}
                </span>
                {a.activity.detail && (
                  <span className="min-w-0 truncate font-mono">
                    {a.activity.detail}
                  </span>
                )}
              </div>
            )}
          </Link>
        ))}
      </div>
    </div>
  );
}

// useSearchParams forces a CSR bailout, so this part must live inside a
// <Suspense> boundary. Extracted into its own component for that reason.
function SidebarNav({ onRouteChange, area }: { onRouteChange: () => void; area: Area }) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const queryString = searchParams.toString();
  const nav = area === "ops" ? OPS_NAV : DEV_NAV;
  useEffect(() => {
    onRouteChange();
  }, [pathname, queryString, onRouteChange]);
  const [manualExpanded, setManualExpanded] = useState<Set<string>>(
    () => new Set(),
  );
  const routeAncestors = useMemo(
    () => ancestorsOfPath(nav, pathname, searchParams),
    [nav, pathname, searchParams],
  );
  const expanded = useMemo(
    () => new Set([...manualExpanded, ...routeAncestors]),
    [manualExpanded, routeAncestors],
  );

  function toggle(id: string) {
    setManualExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  const leafHref = (() => {
    let leaf: string | null = null;
    let bestScore = -1;
    function visit(node: NavNode) {
      if (node.kind === "section") return;
      if (node.kind === "link" && nodeMatches(node.href, pathname, searchParams)) {
        const { pathname: hPath, params } = parseHref(node.href);
        const score = hPath.length + params.length * 100;
        if (score > bestScore) {
          leaf = node.href;
          bestScore = score;
        }
      }
      const children =
        node.kind === "header"
          ? node.children
          : node.kind === "link" && node.children
            ? node.children
            : [];
      for (const c of children) visit(c);
    }
    for (const n of [...nav, { kind: "link", href: "/avatar", label: "助理" } as NavNode]) visit(n);
    return leaf;
  })();

  function renderNode(node: NavNode, depth: number, key: string): React.ReactElement {
    if (node.kind === "section") {
      return (
        <p
          key={key}
          className="pr-3 pb-1 text-[11px] font-semibold uppercase tracking-wider"
          style={{
            color: "var(--text-subtle)",
            // Nested sections (a header's sub-groups) indent with their links.
            paddingLeft: depth === 0 ? 12 : 32,
            paddingTop: key === "n-0" || key.endsWith("-0") ? (depth === 0 ? 0 : 4) : depth === 0 ? 14 : 8,
          }}
        >
          {node.label}
        </p>
      );
    }
    const id = nodeId(node);
    const children =
      node.kind === "header"
        ? node.children
        : node.kind === "link" && node.children
          ? node.children
          : [];
    const hasChildren = children.length > 0;
    const isExpanded = expanded.has(id);
    const padLeft =
      depth === 0 ? 12 : depth === 1 ? 32 : 48;
    const chevSize = 12;

    const Chevron = hasChildren ? (
      <button
        type="button"
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          toggle(id);
        }}
        aria-label={isExpanded ? "collapse" : "expand"}
        className="flex items-center justify-center shrink-0 rounded p-0.5 transition-colors"
        style={{
          color: "var(--text-subtle)",
        }}
        onMouseEnter={(e) => (e.currentTarget.style.color = "var(--text)")}
        onMouseLeave={(e) => (e.currentTarget.style.color = "var(--text-subtle)")}
      >
        {isExpanded ? (
          <ChevronDown size={chevSize} />
        ) : (
          <ChevronRight size={chevSize} />
        )}
      </button>
    ) : null;

    let rowEl: React.ReactElement;
    if (node.kind === "header") {
      // Header rows are toggle-only but styled like a top-level link so
      // 總覽 / 專案管理 / Skills all read at the same visual weight.
      const Icon = node.icon;
      const fontSize = depth === 0 ? 14 : depth === 1 ? 13 : 12;
      rowEl = (
        <div
          role="button"
          tabIndex={0}
          onClick={() => toggle(id)}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              toggle(id);
            }
          }}
          className="flex items-center gap-3 w-full text-left rounded-md py-2 font-medium transition-colors"
          style={{
            paddingLeft: padLeft,
            paddingRight: hasChildren ? 4 : 12,
            fontSize,
            background: "transparent",
            color: "var(--text-muted)",
            border: "none",
            cursor: "pointer",
          }}
          onMouseEnter={(e) => {
            e.currentTarget.style.background = "var(--surface)";
            e.currentTarget.style.color = "var(--text)";
          }}
          onMouseLeave={(e) => {
            e.currentTarget.style.background = "transparent";
            e.currentTarget.style.color = "var(--text-muted)";
          }}
        >
          {Icon ? <Icon size={depth === 0 ? 18 : 16} /> : null}
          <span>{node.label}</span>
          <span className="ml-auto">{Chevron}</span>
        </div>
      );
    } else {
      const { href, label, icon: Icon } = node;
      const active = href === leafHref;
      const fontSize = depth === 0 ? 14 : depth === 1 ? 13 : 12;
      rowEl = (
        <div className="flex items-stretch">
          <Link
            href={href}
            aria-current={active ? "page" : undefined}
            className={`flex items-center gap-3 rounded-md py-2 font-medium flex-1 transition-colors`}
            style={{
              paddingLeft: padLeft,
              paddingRight: hasChildren ? 4 : 12,
              fontSize,
              background: active ? "var(--surface)" : "transparent",
              color: active ? "var(--text)" : "var(--text-muted)",
              boxShadow: active ? "0 0 0 1px var(--border)" : "none",
            }}
            onMouseEnter={(e) => {
              if (!active) {
                e.currentTarget.style.background = "var(--surface)";
                e.currentTarget.style.color = "var(--text)";
              }
            }}
            onMouseLeave={(e) => {
              if (!active) {
                e.currentTarget.style.background = "transparent";
                e.currentTarget.style.color = "var(--text-muted)";
              }
            }}
          >
            {Icon ? <Icon size={depth === 0 ? 18 : 16} /> : null}
            <span>{label}</span>
          </Link>
          {hasChildren && (
            <div className="flex items-center pr-2">{Chevron}</div>
          )}
        </div>
      );
    }

    return (
      <div key={key}>
        {rowEl}
        {hasChildren && isExpanded && (
          <div>
            {children.map((c, i) => renderNode(c, depth + 1, `${key}-${i}`))}
          </div>
        )}
      </div>
    );
  }

  return (
    <nav className="flex flex-col gap-0.5 px-2">
      {nav.map((n, i) => renderNode(n, 0, `n-${i}`))}
      {renderNode({ kind: "link", href: "/avatar", label: "助理", icon: UserRound }, 0, "avatar")}
    </nav>
  );
}

export default function Sidebar() {
  const pathname = usePathname();
  const [email, setEmail] = useState("");
  const [loggingOut, setLoggingOut] = useState(false);
  const [logoutError, setLogoutError] = useState("");
  const [isOpen, setIsOpen] = useState(false);
  const lastArea = useSyncExternalStore(subscribeStoredArea, readStoredArea, defaultArea);
  const routeArea: Area | null = pathname === "/ops" || pathname.startsWith("/ops/")
    ? "ops"
    : pathname === "/dev" || pathname.startsWith("/dev/")
      ? "dev"
      : null;
  const area = routeArea ?? lastArea;
  const closeDrawer = useCallback(() => setIsOpen(false), []);

  useEffect(() => {
    try {
      if (routeArea) localStorage.setItem("rivendell-area", routeArea);
    } catch {
      // Storage may be unavailable in private browsing.
    }
  }, [routeArea]);

  useEffect(() => {
    if (pathname === "/login") return;
    apiFetch<{ email: string }>("/api/auth/me")
      .then((user) => setEmail(user.email))
      .catch(() => {});
  }, [pathname]);

  async function logout() {
    const fallback = "登出失敗，請再試一次";
    setLoggingOut(true);
    setLogoutError("");
    try {
      const response = await fetch("/api/auth/logout", { method: "POST" });
      if (response.ok) {
        window.location.assign("/login");
        return;
      }
      const body = await response.json();
      setLogoutError(typeof body?.detail === "string" && body.detail.trim() ? body.detail : fallback);
    } catch {
      setLogoutError(fallback);
    } finally {
      setLoggingOut(false);
    }
  }

  useEffect(() => {
    if (!isOpen) return;

    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeDrawer();
    };
    const desktopQuery = window.matchMedia("(min-width: 768px)");
    const onDesktop = (event: MediaQueryListEvent) => {
      if (event.matches) closeDrawer();
    };
    document.addEventListener("keydown", onKeyDown);
    desktopQuery.addEventListener("change", onDesktop);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", onKeyDown);
      desktopQuery.removeEventListener("change", onDesktop);
    };
  }, [isOpen, closeDrawer]);

  if (pathname === "/login") return null;

  return (
    <>
      <header
        className="sticky top-0 z-30 flex min-w-0 items-center gap-2 border-b px-4 py-3 md:hidden"
        style={{ background: "var(--surface)", borderColor: "var(--border)" }}
      >
        <Logo size={24} withWordmark={false} />
        <AreaSwitch area={area} className="mx-auto w-full max-w-52" />
        <button
          type="button"
          aria-label="開啟選單"
          aria-expanded={isOpen}
          aria-controls="dashboard-sidebar"
          onClick={() => setIsOpen(true)}
          className="flex shrink-0 items-center gap-1 rounded-md px-1 py-1.5 text-sm"
          style={{ color: "var(--text)" }}
        >
          <Menu size={18} aria-hidden="true" />
          選單
        </button>
      </header>
      {isOpen && (
        <button
          type="button"
          aria-label="關閉選單"
          onClick={closeDrawer}
          className="fixed inset-0 z-40 md:hidden"
          style={{ background: "var(--text)", opacity: 0.5 }}
        />
      )}
      <aside
        id="dashboard-sidebar"
        className={`fixed inset-y-0 left-0 z-50 flex h-dvh w-56 shrink-0 flex-col overflow-y-auto transition-[transform,visibility] duration-150 motion-reduce:transition-none md:static md:z-auto md:h-auto md:min-h-screen md:translate-x-0 md:overflow-visible md:transition-none ${isOpen ? "visible translate-x-0" : "invisible -translate-x-full md:visible"}`}
        style={{
          background: "var(--surface-2)",
          borderRight: "1px solid var(--border)",
        }}
        onClickCapture={(event) => {
          if ((event.target as HTMLElement).closest("a[href]")) closeDrawer();
        }}
      >
        <button
          type="button"
          aria-label="關閉選單"
          onClick={closeDrawer}
          className="absolute right-3 top-5 rounded-md p-2 md:hidden"
          style={{ color: "var(--text)" }}
        >
          <X size={18} aria-hidden="true" />
        </button>
        <div className="px-4 pt-6 pb-1">
          <Logo size={28} />
        </div>
        <p
          className="px-4 pb-5 font-mono text-[11px]"
          style={{ color: "var(--text-muted)", letterSpacing: "0.02em" }}
        >
          council of skills · refuge of work
        </p>

        <div className="hidden px-3 pb-4 md:block">
          <AreaSwitch area={area} />
        </div>

        <Suspense fallback={null}>
          <SidebarNav onRouteChange={closeDrawer} area={area} />
        </Suspense>

        <div className="mt-auto">
          {area === "ops" && <RunningAgentsPanel />}
          <div className="border-t border-border px-4 py-4">
            <p className="truncate text-xs text-muted" title={email}>{email}</p>
            <button type="button" onClick={logout} disabled={loggingOut}
              className="mt-2 flex items-center gap-2 text-xs text-muted hover:text-text disabled:opacity-50">
              <LogOut size={14} aria-hidden="true" />登出
            </button>
            {logoutError && (
              <p role="alert" className="mt-2 text-xs [overflow-wrap:anywhere] text-[var(--status-err)]">
                {logoutError}
              </p>
            )}
          </div>
        </div>
      </aside>
    </>
  );
}
