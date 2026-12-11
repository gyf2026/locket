import React from "react";

export interface CardProps {
  title?: React.ReactNode;
  subtitle?: React.ReactNode;
  actions?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
  muted?: boolean;
}

export function Card({ title, subtitle, actions, children, className = "", muted = false }: CardProps) {
  return (
    <section
      className={`lk-card p-4 sm:p-5 ${muted ? "opacity-65" : ""} ${className}`.trim()}
    >
      {(title || subtitle || actions) && (
        <header className="mb-3 flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 flex-1 wrap-anywhere">
            {title && <h2 className="m-0 text-base font-semibold leading-snug">{title}</h2>}
            {subtitle && (
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">{subtitle}</p>
            )}
          </div>
          {actions && <div className="ml-auto flex flex-wrap items-center justify-end gap-2">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}
