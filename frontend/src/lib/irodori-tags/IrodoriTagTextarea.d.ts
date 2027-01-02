import type { ForwardRefExoticComponent, RefAttributes, TextareaHTMLAttributes } from "react";
export interface IrodoriTagTextareaProps extends Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "onChange" | "value"> {
  enabled?: boolean; showTools?: boolean; value: string; onValueChange: (value: string) => void;
}
export const IrodoriTagTextarea: ForwardRefExoticComponent<IrodoriTagTextareaProps & RefAttributes<HTMLTextAreaElement>>;
