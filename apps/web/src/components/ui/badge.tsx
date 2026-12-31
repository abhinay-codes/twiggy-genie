import type { HTMLAttributes } from "react";

import { cn } from "@/lib/utils";

export type BadgeTone = "coral" | "herb" | "saffron" | "berry" | "neutral";

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  tone?: BadgeTone;
}

const toneClasses: Record<BadgeTone, string> = {
  coral: "bg-coral-soft text-coral",
  herb: "bg-herb-soft text-herb",
  saffron: "bg-saffron-soft text-saffron",
  berry: "bg-berry-soft text-berry",
  neutral: "bg-sand text-charcoal-soft",
};

export function Badge({
  className,
  tone = "neutral",
  ...props
}: BadgeProps) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold tracking-wide",
        toneClasses[tone],
        className,
      )}
      {...props}
    />
  );
}
