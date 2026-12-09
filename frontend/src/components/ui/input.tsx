import * as React from "react";
import { cn } from "../../lib/utils";

export const Input = React.forwardRef<HTMLInputElement, React.ComponentProps<"input">>(
  ({ className, ...props }, ref) => (
    <input
      ref={ref}
      className={cn(
        "flex h-10 w-full rounded-md border border-mist bg-white px-3 text-sm text-ink outline-none placeholder:text-ink/40 focus:border-fern",
        className,
      )}
      {...props}
    />
  ),
);
Input.displayName = "Input";
