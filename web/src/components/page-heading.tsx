import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";

export function PageHeading({ icon: Icon, title, description, actions, children }: {
  icon?: LucideIcon;
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="space-y-3">
      {children}
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-4">
        <div className="flex min-w-0 items-start gap-3.5 sm:items-center">
          {Icon ? (
            <span className="grid size-11 shrink-0 place-items-center rounded-xl border border-primary/15 bg-primary/10 text-primary sm:size-12" aria-hidden="true">
              <Icon className="size-5 sm:size-6" strokeWidth={1.8} />
            </span>
          ) : null}
          <div className="min-w-0 space-y-1">
            <h1 className="font-display text-[1.65rem] font-bold leading-tight tracking-tight [overflow-wrap:anywhere] sm:text-[2rem]">{title}</h1>
            {description ? <div className="text-sm leading-relaxed text-muted-foreground">{description}</div> : null}
          </div>
        </div>
        {actions ? <div className="flex max-w-full flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
    </header>
  );
}
