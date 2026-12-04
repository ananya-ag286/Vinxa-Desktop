import { AlertTriangle, CheckCircle2, Info, Loader2, X } from "lucide-react";
import { useEffect, useId, useRef, type ButtonHTMLAttributes, type ReactNode, type SelectHTMLAttributes } from "react";

const cx = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(" ");
export { cx };

type Variant = "primary" | "secondary" | "ghost" | "danger" | "record";
type Size = "sm" | "md" | "lg";

const variants: Record<Variant, string> = {
  primary: "bg-accent text-white hover:bg-accent-strong active:bg-accent-strong shadow-card",
  secondary: "bg-surface text-ink border border-line-strong hover:bg-sunken shadow-card",
  ghost: "text-ink-2 hover:bg-sunken hover:text-ink",
  danger: "bg-surface text-rec border border-line-strong hover:bg-rec-soft hover:border-rec/30 shadow-card",
  record: "bg-rec text-white hover:bg-[#b42318] shadow-card",
};
const sizes: Record<Size, string> = {
  sm: "h-7 px-2.5 text-[13px] gap-1.5",
  md: "h-8 px-3 text-[13px] gap-2",
  lg: "h-10 px-4 text-sm gap-2",
};

export function Button({
  variant = "secondary", size = "md", busy = false, icon, children, className, disabled, ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: Size; busy?: boolean; icon?: ReactNode }) {
  return (
    <button
      type="button"
      className={cx(
        "inline-flex items-center justify-center rounded-md font-medium whitespace-nowrap transition-colors duration-100",
        "disabled:opacity-45 disabled:pointer-events-none select-none",
        variants[variant], sizes[size], className,
      )}
      disabled={disabled || busy}
      {...rest}
    >
      {busy ? <Loader2 size={14} className="spin" aria-hidden /> : icon}
      {children}
    </button>
  );
}

export function IconButton({ label, children, className, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { label: string }) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      className={cx("inline-flex h-8 w-8 items-center justify-center rounded-md text-ink-2 hover:bg-sunken hover:text-ink disabled:opacity-40", className)}
      {...rest}
    >
      {children}
    </button>
  );
}

type Tone = "neutral" | "accent" | "rec" | "warn" | "ok";
const tones: Record<Tone, string> = {
  neutral: "bg-sunken text-ink-2 border-line",
  accent: "bg-accent-soft text-accent-strong border-accent-line",
  rec: "bg-rec-soft text-rec border-rec/20",
  warn: "bg-warn-soft text-warn border-warn/20",
  ok: "bg-ok-soft text-ok border-ok/20",
};

export function Badge({ tone = "neutral", children, dot = false }: { tone?: Tone; children: ReactNode; dot?: boolean }) {
  return (
    <span className={cx("inline-flex h-5 items-center gap-1.5 rounded-sm border px-1.5 text-[11.5px] font-medium leading-none", tones[tone])}>
      {dot && <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden />}
      {children}
    </span>
  );
}

export function Field({ label, hint, children, htmlFor }: { label: string; hint?: ReactNode; children: ReactNode; htmlFor?: string }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={htmlFor} className="text-[12.5px] font-medium text-ink-2">{label}</label>
      {children}
      {hint && <p className="text-[12px] text-muted">{hint}</p>}
    </div>
  );
}

const control = "h-8 w-full rounded-md border border-line-strong bg-surface px-2.5 text-[13px] text-ink shadow-card outline-none focus:border-accent focus:ring-2 focus:ring-accent/15 disabled:bg-sunken disabled:text-muted";

export function Select({ children, className, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className={cx(control, "pr-7", className)} {...rest}>{children}</select>;
}

export function TextInput({ className, ...rest }: React.InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cx(control, className)} {...rest} />;
}

export function Spinner({ label, size = 16 }: { label?: string; size?: number }) {
  return (
    <span className="inline-flex items-center gap-2 text-muted" role="status">
      <Loader2 size={size} className="spin" aria-hidden />
      {label && <span className="text-[13px]">{label}</span>}
    </span>
  );
}

export function Banner({ tone, title, children, action, onDismiss }: {
  tone: "info" | "warn" | "error" | "ok"; title: ReactNode; children?: ReactNode; action?: ReactNode; onDismiss?: () => void;
}) {
  const style = {
    info: "bg-accent-soft border-accent-line text-ink",
    warn: "bg-warn-soft border-warn/25 text-ink",
    error: "bg-rec-soft border-rec/25 text-ink",
    ok: "bg-ok-soft border-ok/25 text-ink",
  }[tone];
  const Icon = tone === "ok" ? CheckCircle2 : tone === "info" ? Info : AlertTriangle;
  const iconColor = { info: "text-accent", warn: "text-warn", error: "text-rec", ok: "text-ok" }[tone];
  return (
    <div role={tone === "error" ? "alert" : "status"} className={cx("flex items-start gap-3 rounded-lg border px-3.5 py-3", style)}>
      <Icon size={16} className={cx("mt-0.5 shrink-0", iconColor)} aria-hidden />
      <div className="min-w-0 flex-1">
        <p className="text-[13px] font-semibold">{title}</p>
        {children && <div className="mt-0.5 text-[13px] text-ink-2">{children}</div>}
      </div>
      {action}
      {onDismiss && (
        <IconButton label="Dismiss" onClick={onDismiss} className="-m-1 h-7 w-7">
          <X size={14} />
        </IconButton>
      )}
    </div>
  );
}

export function EmptyState({ icon, title, children, action }: { icon: ReactNode; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center px-6 py-14 text-center">
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-lg border border-line bg-surface text-muted shadow-card">{icon}</div>
      <p className="text-[14px] font-semibold text-ink">{title}</p>
      {children && <p className="mt-1 max-w-sm text-[13px] text-muted">{children}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return <section className={cx("rounded-lg border border-line bg-surface shadow-card", className)}>{children}</section>;
}

export function SectionTitle({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="mb-2.5 flex items-center justify-between gap-3">
      <h2 className="text-[11.5px] font-semibold tracking-[0.06em] text-muted uppercase">{children}</h2>
      {aside}
    </div>
  );
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="rounded-sm border border-line-strong bg-surface px-1.5 py-px font-mono text-[11px] text-ink-2 shadow-card">{children}</kbd>;
}

/** Accessible modal: focus trap, Escape closes, initial focus on the element marked data-autofocus. */
export function Dialog({ open, onClose, title, description, children, footer, width = 480 }: {
  open: boolean; onClose: () => void; title: string; description?: ReactNode; children?: ReactNode; footer: ReactNode; width?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useEffect(() => {
    if (!open) return;
    const prev = document.activeElement as HTMLElement | null;
    const node = ref.current;
    const first = node?.querySelector<HTMLElement>("[data-autofocus]") ?? node?.querySelector<HTMLElement>("button, input, select");
    first?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "Tab" && node) {
        const items = [...node.querySelectorAll<HTMLElement>("button:not([disabled]), input:not([disabled]), select, [tabindex='0']")];
        if (!items.length) return;
        const a = items[0]!;
        const z = items[items.length - 1]!;
        if (e.shiftKey && document.activeElement === a) {
          e.preventDefault();
          z.focus();
        } else if (!e.shiftKey && document.activeElement === z) {
          e.preventDefault();
          a.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      prev?.focus();
    };
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-[rgb(20_20_24/0.32)] p-6">
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId}
        className="w-full rounded-lg border border-line bg-surface shadow-pop" style={{ maxWidth: width }}>
        <div className="px-5 pt-5">
          <h2 id={titleId} className="font-display text-[16px] font-semibold text-ink">{title}</h2>
          {description && <div className="mt-1.5 text-[13px] text-ink-2">{description}</div>}
        </div>
        {children && <div className="px-5 pt-4">{children}</div>}
        <div className="mt-5 flex justify-end gap-2 border-t border-line bg-canvas/60 px-5 py-3 rounded-b-lg">{footer}</div>
      </div>
    </div>
  );
}
