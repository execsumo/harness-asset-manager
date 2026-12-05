import {
  type RefObject,
  type ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import {
  BookOpen,
  ChevronDown,
  Command,
  LayoutDashboard,
  Moon,
  RefreshCw,
  Settings,
  Store,
  SunMedium,
  SlidersHorizontal,
  Terminal,
  Webhook,
  Bot,
  Shield,
} from "lucide-react";
import { Link, NavLink, useLocation } from "react-router-dom";

import { useSidebarModel, type SidebarIconKey } from "../app/capability-registry";
import { ProjectScopeSwitcher, withProject } from "../features/projects/navigation";
import { useProjectContext } from "../features/projects/workspace";
import { AppBrand } from "./AppBrand";
import { LoadingSpinner } from "./LoadingSpinner";
import { useCommonCopy } from "../i18n";
import { useTheme } from "../lib/theme";

interface SidebarProps {
  onRefresh: () => void | Promise<void>;
  refreshPending: boolean;
}

export function Sidebar({ onRefresh, refreshPending }: SidebarProps) {
  const common = useCommonCopy();
  const projectId = useProjectContext();
  const { theme, toggleTheme } = useTheme();

  return (
    <aside className="sidebar ui-scrollbar--thin" aria-label={common.nav.primary}>
      <div className="sidebar__brand">
        <Link to={withProject("/overview", projectId)} className="sidebar__brand-name" aria-label="HarnessAM — overview">
          <AppBrand />
        </Link>
      </div>

      <nav className="sidebar__nav">
        <ProjectScopeSwitcher />
        <UserSidebarNavigation />
      </nav>

      <div className="sidebar__footer">
        <button
          type="button"
          className="sidebar-footer-btn"
          onClick={() => void onRefresh()}
          disabled={refreshPending}
          aria-busy={refreshPending}
        >
          {refreshPending ? <LoadingSpinner size="sm" label={common.actions.refreshing} /> : <RefreshCw size={16} />}
          <span>{common.actions.refresh}</span>
        </button>
        <button
          type="button"
          className="sidebar-footer-btn"
          onClick={toggleTheme}
          aria-label={theme === "light" ? "Switch to dark theme" : "Switch to light theme"}
        >
          {theme === "light" ? <Moon size={16} /> : <SunMedium size={16} />}
          <span>{theme === "light" ? common.nav.dark : common.nav.light}</span>
        </button>
        <NavLink
          to={withProject("/settings", projectId)}
          className={({ isActive }) => `sidebar-footer-btn${isActive ? " is-active" : ""}`}
        >
          <Settings size={16} />
          <span>{common.nav.settings}</span>
        </NavLink>
      </div>
    </aside>
  );
}

function UserSidebarNavigation() {
  const model = useSidebarModel();
  const projectId = useProjectContext();
  return (
    <>
      {model.topLinks.map((link) => (
        <SidebarTopLink
          key={link.key}
          to={withProject(link.to, projectId)}
          label={link.label}
          icon={sidebarIcon(link.iconKey)}
          count={link.count}
        />
      ))}

      {model.groups.map((group) => {
        // Families converged to a single unified page: the heading itself links
        // there instead of expanding to a nested child entry.
        if (group.links.length === 1) {
          const link = group.links[0];
          return (
            <SidebarTopLink
              key={group.key}
              to={withProject(link.to, projectId)}
              label={group.label}
              icon={sidebarIcon(group.iconKey)}
              count={group.count}
            />
          );
        }
        return (
          <NavGroup
            key={group.key}
            label={group.label}
            icon={sidebarIcon(group.iconKey)}
            count={group.count}
          >
            {group.links.map((link) => (
              <SidebarLink
                key={link.key}
                to={withProject(link.to, projectId)}
                label={link.label}
                count={link.count}
              />
            ))}
          </NavGroup>
        );
      })}
    </>
  );
}

function sidebarIcon(iconKey: SidebarIconKey): ReactNode {
  if (iconKey === "skills") return <BookOpen size={16} />;
  if (iconKey === "slash-commands") return <Command size={16} />;
  if (iconKey === "mcp") return <Terminal size={16} />;
  if (iconKey === "hooks") return <Webhook size={16} />;
  if (iconKey === "marketplace") return <Store size={16} />;
  if (iconKey === "agents") return <Bot size={16} />;
  if (iconKey === "permissions") return <Shield size={16} />;
  if (iconKey === "configs") return <SlidersHorizontal size={16} />;
  return <LayoutDashboard size={16} />;
}

function NavGroup({
  label,
  icon,
  count,
  children,
}: {
  label: string;
  icon: ReactNode;
  count?: number | null;
  children: ReactNode;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const listRef = useRef<HTMLDivElement | null>(null);
  const indicator = useNavIndicator(listRef, collapsed);

  return (
    <div className="sidebar-group" data-collapsed={collapsed}>
      <button
        type="button"
        className="sidebar-group__header"
        onClick={() => setCollapsed((v) => !v)}
        aria-expanded={!collapsed}
      >
        {icon}
        <span>{label}</span>
        {count != null ? (
          <>
            {" "}
            <span className="sidebar-group__count">{count}</span>
          </>
        ) : null}
        <ChevronDown className="sidebar-group__chevron" size={14} aria-hidden="true" />
      </button>
      {!collapsed ? (
        <div className="sidebar-group__items" ref={listRef}>
          <span
            className="sidebar-indicator"
            aria-hidden="true"
            data-visible={indicator != null}
            style={
              indicator
                ? {
                    transform: `translate3d(${indicator.left}px, ${indicator.top}px, 0)`,
                    width: `${indicator.width}px`,
                    height: `${indicator.height}px`,
                  }
                : undefined
            }
          />
          {children}
        </div>
      ) : null}
    </div>
  );
}

interface IndicatorRect {
  top: number;
  left: number;
  width: number;
  height: number;
}

function measureActive(list: HTMLDivElement): IndicatorRect | null {
  const active = list.querySelector<HTMLElement>(".sidebar-link.is-active");
  if (!active) {
    return null;
  }
  return {
    top: active.offsetTop,
    left: active.offsetLeft,
    width: active.offsetWidth,
    height: active.offsetHeight,
  };
}

function measureLink(link: HTMLElement): IndicatorRect {
  return {
    top: link.offsetTop,
    left: link.offsetLeft,
    width: link.offsetWidth,
    height: link.offsetHeight,
  };
}

function useNavIndicator(
  listRef: RefObject<HTMLDivElement | null>,
  collapsed: boolean,
): IndicatorRect | null {
  const location = useLocation();
  const [activeRect, setActiveRect] = useState<IndicatorRect | null>(null);
  const [hoverRect, setHoverRect] = useState<IndicatorRect | null>(null);

  const refreshActive = useCallback(() => {
    const list = listRef.current;
    if (!list || collapsed) {
      setActiveRect(null);
      return;
    }
    setActiveRect(measureActive(list));
  }, [listRef, collapsed]);

  useLayoutEffect(() => {
    refreshActive();
  }, [refreshActive, location.pathname]);

  useEffect(() => {
    const list = listRef.current;
    if (!list || collapsed || typeof ResizeObserver === "undefined") {
      return;
    }
    const observer = new ResizeObserver(() => refreshActive());
    observer.observe(list);
    for (const child of Array.from(list.querySelectorAll<HTMLElement>(".sidebar-link"))) {
      observer.observe(child);
    }
    return () => observer.disconnect();
  }, [listRef, collapsed, refreshActive]);

  useEffect(() => {
    const list = listRef.current;
    if (!list || collapsed) {
      return;
    }

    const handlePointerMove = (event: Event): void => {
      const target = (event.target as HTMLElement | null)?.closest<HTMLElement>(".sidebar-link");
      if (!target || !list.contains(target)) {
        return;
      }
      setHoverRect(measureLink(target));
    };

    const clearHover = (): void => {
      setHoverRect(null);
    };

    const handleFocusOut = (event: FocusEvent): void => {
      if (!list.contains(event.relatedTarget as Node | null)) {
        setHoverRect(null);
      }
    };

    list.addEventListener("mouseover", handlePointerMove);
    list.addEventListener("focusin", handlePointerMove);
    list.addEventListener("mouseleave", clearHover);
    list.addEventListener("focusout", handleFocusOut);

    return () => {
      list.removeEventListener("mouseover", handlePointerMove);
      list.removeEventListener("focusin", handlePointerMove);
      list.removeEventListener("mouseleave", clearHover);
      list.removeEventListener("focusout", handleFocusOut);
    };
  }, [listRef, collapsed]);

  return hoverRect ?? activeRect;
}

function SidebarTopLink({
  to,
  label,
  icon,
  count,
}: {
  to: string;
  label: string;
  icon: ReactNode;
  count?: number | null;
}) {
  return (
    <NavLink to={to} className={({ isActive }) => `sidebar-top-link${isActive ? " is-active" : ""}`}>
      {icon}
      <span>{label}</span>
      {count != null ? (
        <>
          {" "}
          <span className="sidebar-group__count" style={{ marginLeft: "auto" }}>{count}</span>
        </>
      ) : null}
    </NavLink>
  );
}

function SidebarLink({
  to,
  label,
  count,
}: {
  to: string;
  label: string;
  count?: number | null;
}) {
  return (
    <NavLink to={to} className={({ isActive }) => `sidebar-link${isActive ? " is-active" : ""}`}>
      <span className="sidebar-link__dot" aria-hidden="true" />
      <span>{label}</span>
      {count != null ? (
        <>
          {" "}
          <span className="sidebar-link__count">{count}</span>
        </>
      ) : null}
    </NavLink>
  );
}
