import { type InputHTMLAttributes, forwardRef, useId } from "react";

import { cn } from "@/lib/utils";

export interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  helperText?: string;
  error?: string;
}

export const Input = forwardRef<HTMLInputElement, InputProps>(
  ({ className, label, helperText, error, id, ...props }, ref) => {
    const generatedId = useId();
    const inputId = id ?? generatedId;
    const messageId = `${inputId}-msg`;

    return (
      <div className="flex w-full flex-col gap-1.5">
        {label && (
          <label
            htmlFor={inputId}
            className="text-sm font-medium text-charcoal"
          >
            {label}
          </label>
        )}
        <input
          ref={ref}
          id={inputId}
          aria-invalid={error ? true : undefined}
          aria-describedby={error || helperText ? messageId : undefined}
          className={cn(
            "h-11 w-full rounded-xl border bg-surface px-3.5 text-sm text-charcoal placeholder:text-muted/70 transition-colors",
            error
              ? "border-berry focus-visible:outline-berry"
              : "border-border hover:border-border-strong focus-visible:border-coral",
            "disabled:cursor-not-allowed disabled:bg-sand/70 disabled:opacity-70",
            className,
          )}
          {...props}
        />
        {error ? (
          <p id={messageId} role="alert" className="text-xs font-medium text-berry">
            {error}
          </p>
        ) : helperText ? (
          <p id={messageId} className="text-xs text-muted">
            {helperText}
          </p>
        ) : null}
      </div>
    );
  },
);

Input.displayName = "Input";
