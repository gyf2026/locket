import React from "react";

export type ButtonVariant = "default" | "primary" | "accent" | "danger" | "danger-ghost" | "ghost";
export type ButtonSize = "sm" | "md" | "lg";

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
}

const VARIANT_CLASS: Record<ButtonVariant, string> = {
  default: "lk-btn",
  primary: "lk-btn lk-btn-primary",
  accent: "lk-btn lk-btn-accent",
  danger: "lk-btn lk-btn-danger",
  "danger-ghost": "lk-btn lk-btn-ghost lk-btn-danger-ghost",
  ghost: "lk-btn lk-btn-ghost",
};

const SIZE_CLASS: Record<ButtonSize, string> = {
  sm: "px-2.5 py-1 text-xs",
  md: "px-3.5 py-1.5 text-sm",
  lg: "px-5 py-2.5 text-base",
};

export function Button({
  variant = "default",
  size = "md",
  className = "",
  type = "button",
  children,
  ...rest
}: ButtonProps) {
  return (
    <button
      type={type}
      className={`${VARIANT_CLASS[variant]} ${SIZE_CLASS[size]} ${className}`.trim()}
      {...rest}
    >
      {children}
    </button>
  );
}
