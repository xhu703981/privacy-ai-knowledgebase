import * as React from "react";
import { cn } from "../../lib/utils";

export const Input = React.forwardRef<HTMLInputElement, React.ComponentProps<"input">>(
  ({ className, ...props }, ref) => (
    <input
      ref={ref}
      className={cn(
        "flex h-10 w-full rounded-md border border-white/15 bg-white/5 px-3 text-sm text-paper outline-none placeholder:text-white/35 focus:border-emerald-200/50",
        className,
      )}
      {...props}
    />
  ),
);
Input.displayName = "Input";
