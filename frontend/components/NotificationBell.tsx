"use client";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { Bell, X, Clock, AlertCircle, Info, CheckCircle2, CheckCheck, Smartphone, MessageCircle, Phone, IndianRupee, Package, MessageSquare } from "lucide-react";
import { useNotifications } from "@/hooks/useNotifications";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { useRouter } from "next/navigation";
import {
  alertHref,
  alertKindFor,
  canSeeAlert,
  cleanMessage,
  filterByChip,
  timeAgo,
  visibleChips,
  type AlertCategory,
  type AlertIcon,
  type BellAlert,
  type ChipKey,
} from "@/components/bell/alertKinds";
import { groupByDay, severityFor } from "@/components/bell/alertGroups";
import { isPushSupported, requestAndSyncPushSubscription } from "@/lib/push";
import { toast } from "sonner";
import { api } from "@/lib/api";

const ICONS: Record<AlertIcon, React.ReactNode> = {
  chat: <MessageCircle size={14} />,
  phone: <Phone size={14} />,
  money: <IndianRupee size={14} />,
  box: <Package size={14} />,
  sms: <MessageSquare size={14} />,
  alert: <AlertCircle size={14} />,
  info: <Info size={14} />,
};

const CATEGORY_STYLE: Record<AlertCategory, { border: string; iconBg: string }> = {
  needs_you: { border: "border-l-amber-500", iconBg: "bg-amber-100 text-amber-700" },
  money: { border: "border-l-emerald-500", iconBg: "bg-emerald-100 text-emerald-700" },
  stock: { border: "border-l-sky-500", iconBg: "bg-sky-100 text-sky-700" },
  calls: { border: "border-l-primary", iconBg: "bg-primary-light text-primary" },
  other: { border: "border-l-slate-400", iconBg: "bg-slate-100 text-slate-600" },
};

export function NotificationBell() {
  const router = useRouter();
  const { role, permissions } = useAuthRole();
  const { notifications, recent, loadRecent, callbacks, markRead, markAllRead } = useNotifications();
  const [isOpen, setIsOpen] = useState(false);
  const [chip, setChip] = useState<ChipKey>("all");
  const who = { isOwner: role === "owner", permissions };

  // Opening the bell loads the last 7 days (read + unread).
  const newestUnreadId = notifications[0]?.id ?? null;
  const recentRef = useRef(recent);
  recentRef.current = recent;
  useEffect(() => {
    if (isOpen) void loadRecent();
  }, [isOpen, loadRecent]);
  // A different newest unread alert that the 7-day list has not seen = something new arrived: reload.
  // Dismissing an alert yourself leaves the newest id already in the list, so it does not refetch.
  useEffect(() => {
    if (!isOpen || !newestUnreadId) return;
    if (recentRef.current?.some((n) => n.id === newestUnreadId)) return;
    void loadRecent();
  }, [isOpen, newestUnreadId, loadRecent]);

  // On laptops the panel opens under the bell but always stays on screen and clear of the
  // sidebar: on Chats the bell sits near the sidebar, where a right-aligned panel ran under it.
  // It is drawn on <body> so no parent box can clip it or put it behind the sidebar.
  const bellRef = useRef<HTMLButtonElement>(null);
  const [anchor, setAnchor] = useState<{ top: number; left: number; maxHeight: number } | null>(null);
  const placePanel = useCallback(() => {
    const bell = bellRef.current;
    if (!bell || !window.matchMedia("(min-width: 768px)").matches) {
      setAnchor(null);
      return;
    }
    const r = bell.getBoundingClientRect();
    const width = 384;
    const gap = 12;
    const sidebar = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--sidebar-width")) || 0;
    const left = Math.max(sidebar + gap, Math.min(r.right - width, window.innerWidth - width - gap));
    const top = r.bottom + gap;
    setAnchor({ top, left, maxHeight: Math.min(window.innerHeight * 0.8, window.innerHeight - top - gap) });
  }, []);
  useLayoutEffect(() => {
    if (!isOpen) return;
    placePanel();
    window.addEventListener("resize", placePanel);
    return () => window.removeEventListener("resize", placePanel);
  }, [isOpen, placePanel]);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setIsOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isOpen]);

  // Until the 7-day list arrives, show the unread list the app already has.
  const allAlerts: BellAlert[] = (recent ?? notifications).filter((n) => canSeeAlert(n, who));
  const chips = visibleChips(allAlerts);
  const activeChip: ChipKey = chips.some((c) => c.key === chip) ? chip : "all";
  const shownAlerts = filterByChip(allAlerts, activeChip);
  const unreadAlerts = notifications.filter((n) => canSeeAlert(n, who));
  const showCallbacks = callbacks.length > 0 && (activeChip === "all" || activeChip === "calls");
  const dayGroups = groupByDay(shownAlerts, new Date());
  const [pushPermission, setPushPermission] = useState<NotificationPermission | "unsupported">("unsupported");

  useEffect(() => {
    if (!isPushSupported()) {
      setPushPermission("unsupported");
      return;
    }
    setPushPermission(Notification.permission);
  }, []);

  const handleMarkRead = (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    markRead(id);
  };

  const handleMarkAllRead = async () => {
    await markAllRead();
  };

  const handleCallbackClick = () => {
    setIsOpen(false);
    router.push("/dashboard/telecalling");
  };

  const totalUnread = unreadAlerts.length + callbacks.length;

  const handleAction = (n: BellAlert, href: string) => {
    if (!n.is_read) void markRead(n.id);
    setIsOpen(false);
    router.push(href);
  };
  const canEnablePush = pushPermission === "default";

  const handleEnablePush = async () => {
    try {
      const result = await requestAndSyncPushSubscription();
      if (result.enabled) {
        setPushPermission("granted");
        toast.success("Mobile push notifications enabled");
      } else {
        setPushPermission(Notification.permission);
        if (result.reason === "missing_key") {
          const status = await api.push.status().catch(() => null);
          if (status && !status.public_key_configured && !status.private_key_configured) {
            toast.info("Push alerts are not configured on the server yet. In-app notifications still work.");
          } else {
            toast.info("Push alerts need server setup. In-app notifications still work.");
          }
        } else {
          toast.error("Push permission was not granted");
        }
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to enable push notifications");
    }
  };

  const renderAlert = (n: BellAlert) => {
    const kind = alertKindFor(n.type);
    const urgent = severityFor(n) === "urgent";
    const href = alertHref(n);
    const style = CATEGORY_STYLE[kind.category];
    const iconBg = urgent && !n.is_read ? "bg-red-100 text-danger" : style.iconBg;
    const showOpenChat = urgent && kind.action?.label === "Open chat" && !!href;
    return (
      <div
        key={n.id}
        role={href ? "button" : undefined}
        tabIndex={href ? 0 : undefined}
        onClick={href ? () => handleAction(n, href) : undefined}
        onKeyDown={
          href
            ? (e) => {
                if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {
                  e.preventDefault();
                  handleAction(n, href);
                }
              }
            : undefined
        }
        className={`group relative flex gap-2.5 rounded-xl px-2.5 py-2.5 transition-colors ${
          urgent && !n.is_read ? "bg-danger/5 hover:bg-danger/10" : "hover:bg-[#f8fafc]"
        } ${href ? "cursor-pointer" : ""}`}
      >
        <span className="flex w-2 shrink-0 justify-center pt-3" aria-hidden="true">
          {!n.is_read && <span className="h-[7px] w-[7px] rounded-full bg-primary" />}
        </span>
        <div className={`mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full ${iconBg}`}>
          {ICONS[kind.icon]}
        </div>
        <div className="min-w-0 flex-1">
          <p className={`font-display text-sm break-words ${n.is_read ? "font-normal text-[#64748b]" : "font-medium text-[#13284A]"}`}>
            {n.title}
          </p>
          <p className={`mt-0.5 font-body text-xs leading-relaxed break-words ${n.is_read ? "text-[#64748b]" : "text-[#334155]"}`}>
            {cleanMessage(n.message)}
          </p>
          <p className="mt-1 font-body text-xs text-[#64748b]">
            {kind.module} · {timeAgo(n.created_at)}
          </p>
          {showOpenChat && href && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                handleAction(n, href);
              }}
              className="mt-2 inline-flex min-h-[32px] items-center rounded-lg border border-[#cbd5e1] bg-white px-3 py-1 text-xs font-bold text-[#13284A] transition-colors hover:bg-[#f1f5f9]"
            >
              Open chat
            </button>
          )}
        </div>
        {!n.is_read && (
          <button
            onClick={(e) => handleMarkRead(n.id, e)}
            className="shrink-0 self-start rounded-lg p-1.5 text-[#94a3b8] opacity-100 transition-all hover:bg-white hover:text-primary focus-visible:opacity-100 md:opacity-0 md:group-hover:opacity-100"
            title="Mark as read"
            aria-label="Mark as read"
          >
            <CheckCircle2 size={16} />
          </button>
        )}
      </div>
    );
  };

  return (
    <div className="relative">
      {/* Bell Button */}
      <button
        ref={bellRef}
        onClick={() => setIsOpen(!isOpen)}
        className="relative flex items-center justify-center w-[34px] h-[34px] rounded-full bg-primary-50 ring-1 ring-inset ring-primary-200 transition hover:scale-105 hover:bg-primary-100 group"
        title="Alerts"
        aria-label={totalUnread > 0 ? `Alerts, ${totalUnread} new` : "Alerts"}
        aria-expanded={isOpen}
      >
        <Bell size={16} className="text-primary" />
        {totalUnread > 0 && (
          <span className="absolute -top-1.5 -right-1.5 min-w-[22px] h-[22px] px-1.5 bg-[#f0643f] text-white text-[10px] font-black rounded-full flex items-center justify-center ring-4 ring-white shadow-sm">
            {totalUnread > 99 ? "99+" : totalUnread}
          </span>
        )}
      </button>

      {/* Dropdown Panel */}
      {isOpen && createPortal(
        <>
          <div className="fixed inset-0 z-40" onClick={() => setIsOpen(false)} />
          <div
            style={anchor ?? undefined}
            className="fixed inset-x-3 top-[calc(4.5rem+env(safe-area-inset-top))] bottom-[calc(5.25rem+env(safe-area-inset-bottom))] z-50 flex flex-col overflow-hidden rounded-3xl border border-[#e2e8f0]/60 bg-white/95 shadow-2xl backdrop-blur-xl animate-in fade-in slide-in-from-top-4 duration-200 md:inset-auto md:max-h-[80vh] md:w-96"
          >
            {/* Header */}
            <div className="flex items-center justify-between gap-2 border-b border-[#f1f5f9] px-5 py-3.5">
              <div className="flex items-baseline gap-2">
                <h3 className="font-display text-sm font-black text-[#13284A]">Alerts</h3>
                {totalUnread > 0 && <span className="font-body text-xs text-[#64748b]">{totalUnread} new</span>}
              </div>
              <div className="flex items-center gap-1">
                {unreadAlerts.length > 0 && (
                  <button
                    onClick={handleMarkAllRead}
                    className="flex items-center gap-1 rounded-xl p-1.5 text-xs font-bold text-primary transition-all hover:bg-primary-light/50 hover:text-primary-dark"
                    title="Mark all as read"
                  >
                    <CheckCheck size={14} />
                    Mark all read
                  </button>
                )}
                <button
                  onClick={() => setIsOpen(false)}
                  className="rounded-xl p-1.5 text-[#94a3b8] transition-colors hover:bg-[#f1f5f9]/50 hover:text-[#1e293b]"
                  aria-label="Close alerts"
                >
                  <X size={16} />
                </button>
              </div>
            </div>

            {/* Chips */}
            {chips.length > 1 && (
              <div className="flex flex-wrap gap-1.5 border-b border-[#f1f5f9] px-4 py-2.5" role="group" aria-label="Filter alerts">
                {chips.map((c) => (
                  <button
                    key={c.key}
                    type="button"
                    aria-pressed={activeChip === c.key}
                    onClick={() => setChip(c.key)}
                    className={`rounded-full px-3 py-1 text-xs font-bold transition-colors ${
                      activeChip === c.key
                        ? "bg-[#13284A] text-white"
                        : "bg-[#f1f5f9] text-[#334155] hover:bg-[#e2e8f0]"
                    }`}
                  >
                    {c.label}
                  </button>
                ))}
              </div>
            )}

            {/* Phone alerts: a slim row pinned above the list */}
            {canEnablePush && (
              <div className="flex items-center gap-2.5 border-b border-[#f1f5f9] bg-primary-light/40 px-4 py-2">
                <Smartphone size={14} className="shrink-0 text-primary" />
                <p className="flex-1 font-body text-xs text-[#334155]">
                  <span className="font-bold text-[#13284A]">Enable phone alerts</span> for new leads while Anril is in the background
                </p>
                <button
                  type="button"
                  onClick={handleEnablePush}
                  className="shrink-0 rounded-lg border border-primary-muted bg-white px-2.5 py-1 text-xs font-bold text-primary transition-colors hover:bg-primary-light"
                >
                  Turn on
                </button>
              </div>
            )}

            {/* List grouped by day */}
            <div className="flex-1 overflow-y-auto px-2.5 py-2">
              {dayGroups.length === 0 && !showCallbacks ? (
                <div className="flex flex-col items-center gap-2 py-16 text-center font-body text-sm text-[#94a3b8]">
                  <CheckCircle2 size={32} className="text-[#d6cfc9]" />
                  {activeChip === "all" ? "All caught up!" : "Nothing here right now."}
                </div>
              ) : (
                <div className="space-y-3">
                  {(["Today", "Yesterday", "Earlier this week"] as const).map((label) => {
                    const group = dayGroups.find((g) => g.label === label);
                    const withCallbacks = label === "Today" && showCallbacks;
                    if (!group && !withCallbacks) return null;
                    return (
                      <section key={label} aria-label={label}>
                        <h4 className="px-2.5 pb-1 text-[11px] font-bold uppercase tracking-widest text-[#94a3b8]">{label}</h4>
                        {withCallbacks && (
                          <div className="mb-1.5">
                            <div className="flex items-center gap-1.5 px-2.5 pb-1 text-xs font-bold text-amber-600">
                              <Clock size={11} />
                              Due callbacks ({callbacks.length})
                            </div>
                            {callbacks.map((cb) => (
                              <div
                                key={cb.id}
                                role="button"
                                tabIndex={0}
                                onClick={handleCallbackClick}
                                onKeyDown={(e) => {
                                  if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {
                                    e.preventDefault();
                                    handleCallbackClick();
                                  }
                                }}
                                className="group flex cursor-pointer gap-2.5 rounded-xl px-2.5 py-2.5 transition-colors hover:bg-[#f8fafc]"
                              >
                                <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-amber-100 text-amber-600">
                                  <Clock size={13} />
                                </div>
                                <div className="min-w-0 flex-1">
                                  <p className="truncate font-display text-sm font-medium text-[#13284A]">
                                    {cb.lead?.name || "Unnamed Lead"}
                                  </p>
                                  <p className="mt-0.5 truncate font-body text-xs text-[#334155]">{cb.lead?.phone || "No phone"}</p>
                                  {cb.message_preview && (
                                    <p className="mt-1 line-clamp-1 font-body text-xs italic text-[#64748b]">
                                      &quot;{cb.message_preview}&quot;
                                    </p>
                                  )}
                                </div>
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleCallbackClick();
                                  }}
                                  className="shrink-0 self-center rounded-lg bg-amber-500 px-3 py-1 font-label text-xs font-bold text-white transition-colors hover:bg-amber-600"
                                >
                                  Call
                                </button>
                              </div>
                            ))}
                          </div>
                        )}
                        {group?.items.map(renderAlert)}
                      </section>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Footer */}
            <div className="border-t border-[#f1f5f9] px-4 py-2.5 text-xs text-[#64748b]">
              Choose which alerts you get in{" "}
              <Link
                href="/dashboard/settings/notifications"
                onClick={() => setIsOpen(false)}
                className="font-bold text-primary underline-offset-2 hover:underline"
              >
                Settings › Alerts &amp; automations
              </Link>
            </div>
          </div>
        </>,
        document.body,
      )}
    </div>
  );
}
