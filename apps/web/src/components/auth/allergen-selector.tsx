"use client";

import { Check } from "lucide-react";

import { CANONICAL_ALLERGENS } from "@/lib/schemas/auth";
import { cn } from "@/lib/utils";

export interface AllergenSelectorProps {
  value: string[];
  onChange: (next: string[]) => void;
  disabled?: boolean;
  error?: string;
}

export function AllergenSelector({
  value,
  onChange,
  disabled = false,
  error,
}: AllergenSelectorProps) {
  function toggle(code: string) {
    if (disabled) return;
    if (value.includes(code)) {
      onChange(value.filter((item) => item !== code));
    } else {
      onChange([...value, code].sort());
    }
  }

  return (
    <fieldset disabled={disabled} className="space-y-2">
      <legend className="text-sm font-medium text-charcoal">
        Allergens to exclude{" "}
        <span className="font-normal text-muted">(optional)</span>
      </legend>
      <div className="flex flex-wrap gap-2">
        {CANONICAL_ALLERGENS.map(({ code, label }) => {
          const selected = value.includes(code);
          return (
            <button
              key={code}
              type="button"
              aria-pressed={selected}
              onClick={() => toggle(code)}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-full border px-3.5 py-1.5 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60",
                selected
                  ? "border-coral bg-coral-soft text-coral"
                  : "border-border bg-surface text-charcoal-soft hover:border-border-strong hover:bg-sand",
              )}
            >
              {selected && <Check className="h-3.5 w-3.5" aria-hidden="true" />}
              {label}
            </button>
          );
        })}
      </div>
      {error && (
        <p role="alert" className="text-xs font-medium text-berry">
          {error}
        </p>
      )}
    </fieldset>
  );
}
