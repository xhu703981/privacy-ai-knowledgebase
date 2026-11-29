import * as React from "react";
import { cn } from "../../lib/utils";

export const Textarea = React.forwardRef<HTMLTextAreaElement, React.ComponentProps<"textarea">>(
  ({ className, ...props }, ref) => (
    <textarea
      ref={ref}
      className={cn(
        "min-h-24 w-full resize-y rounded-xl border border-mist bg-white px-3 py-3 text-sm text-ink outline-none placeholder:text-ink/35 focus:border-fern",
        className,
      )}
      {...props}
    />
  ),
);
Textarea.displayName = "Textarea";
