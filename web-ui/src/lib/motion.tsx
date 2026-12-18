import type { ReactNode } from "react";
import { domMax, LazyMotion, MotionConfig } from "motion/react";

export const SPRING_PILL = { type: "spring", stiffness: 420, damping: 34, mass: 0.8 } as const;
export const SPRING_OVERLAY = { type: "spring", stiffness: 380, damping: 32, mass: 0.9 } as const;
export const SPRING_TOAST = { type: "spring", stiffness: 400, damping: 30 } as const;
export const EASE_APPLE = [0.22, 1, 0.36, 1] as const;

export function MotionRoot({ children }: { children: ReactNode }) {
  return (
    <LazyMotion features={domMax} strict>
      <MotionConfig reducedMotion="user">{children}</MotionConfig>
    </LazyMotion>
  );
}
