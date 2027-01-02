"use client";

import { useState } from "react";
import {
  BookOpen, Bot, ChartNoAxesColumn, ClipboardCheck, CodeXml, Compass,
  FileText, Image, Megaphone, Network, NotebookPen, Search,
  Settings2, ShieldCheck, UserRound, Video, Wrench, type LucideIcon,
} from "lucide-react";
import type { ConversationParticipant } from "@/lib/jobs-api";

type IconKind = "owner" | "director" | "design" | "implementation" | "worker" | "review" | "verification" | "recorder" | "system" | "research" | "writing" | "image" | "video" | "operations" | "survey" | "social" | "library";

const ICONS: Record<IconKind, LucideIcon> = {
  owner: UserRound,
  director: Compass,
  design: Network,
  implementation: CodeXml,
  worker: Bot,
  review: ClipboardCheck,
  verification: ShieldCheck,
  recorder: NotebookPen,
  system: Settings2,
  research: Search,
  writing: FileText,
  image: Image,
  video: Video,
  operations: Wrench,
  survey: ChartNoAxesColumn,
  social: Megaphone,
  library: BookOpen,
};

const ROLE_ICONS: Readonly<Record<string, IconKind>> = {
  owner: "owner",
  lead: "director",
  director: "director",
  lead_child: "design",
  plan: "design",
  design: "design",
  worker: "worker",
  work: "implementation",
  reviewer: "review",
  review: "review",
  verifier: "verification",
  verify: "verification",
  recorder: "recorder",
  system: "system",
};

// The conversation API also reports addressed team messages as generic
// workers. Recognize the exact built-in display names for presentation only.
// This mapping never affects agent identity, routing or execution.
const BUILTIN_ICONS = new Map<string, IconKind>([
  ["指揮", "director"],
  ["統括", "director"],
  ["設計", "design"],
  ["設計担当", "design"],
  ["開発リーダー", "design"],
  ["実装", "implementation"],
  ["実装担当", "implementation"],
  ["レビュー", "review"],
  ["レビュー担当", "review"],
  ["検証", "verification"],
  ["検証担当", "verification"],
  ["実行監査役", "verification"],
  ["秘書", "recorder"],
  ["記録係", "recorder"],
  ["司書", "library"],
  ["調査リーダー", "research"],
  ["文章リーダー", "writing"],
  ["画像リーダー", "image"],
  ["動画リーダー", "video"],
  ["運用リーダー", "operations"],
  ["アンケート担当", "survey"],
  ["SNS リーダー", "social"],
]);

const TONES: Record<IconKind, string> = {
  owner: "bg-teal-500/15 text-teal-800 dark:text-teal-200",
  director: "bg-indigo-500/15 text-indigo-800 dark:text-indigo-200",
  design: "bg-violet-500/15 text-violet-800 dark:text-violet-200",
  implementation: "bg-sky-500/15 text-sky-800 dark:text-sky-200",
  worker: "bg-sky-500/15 text-sky-800 dark:text-sky-200",
  review: "bg-amber-500/15 text-amber-800 dark:text-amber-200",
  verification: "bg-emerald-500/15 text-emerald-800 dark:text-emerald-200",
  recorder: "bg-muted text-muted-foreground",
  system: "bg-muted text-foreground",
  research: "bg-cyan-500/15 text-cyan-800 dark:text-cyan-200",
  writing: "bg-blue-500/15 text-blue-800 dark:text-blue-200",
  image: "bg-pink-500/15 text-pink-800 dark:text-pink-200",
  video: "bg-purple-500/15 text-purple-800 dark:text-purple-200",
  operations: "bg-orange-500/15 text-orange-800 dark:text-orange-200",
  survey: "bg-lime-500/15 text-lime-800 dark:text-lime-200",
  social: "bg-rose-500/15 text-rose-800 dark:text-rose-200",
  library: "bg-muted text-foreground",
};

export function ConversationRoleAvatar({ participant, name, size = 30 }: {
  participant?: ConversationParticipant;
  name?: string;
  size?: number;
}) {
  const label = name ?? participant?.name ?? "システム";
  const title = participant?.role_label ? `${label}（${participant.role_label}）` : label;
  const thumbnail = participant?.thumbnail_url;
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const role = participant?.role ?? "system";
  const mappedRole = Object.hasOwn(ROLE_ICONS, role) ? ROLE_ICONS[role] : undefined;
  const kind = role === "owner" || role === "system"
    ? mappedRole!
    : BUILTIN_ICONS.get(label) ?? mappedRole ?? "worker";
  const Icon = ICONS[kind];
  const style = { width: size, height: size };
  const className = "shrink-0 rounded-full ring-1 ring-border/50";

  if (thumbnail && failedUrl !== thumbnail) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img src={thumbnail} alt={label} title={title} style={style} className={className + " block object-cover"} onError={() => setFailedUrl(thumbnail)} />
    );
  }

  return (
    <span role="img" aria-label={label} title={title} data-role-icon={kind}
      className={className + " grid place-items-center " + TONES[kind]} style={style}>
      <Icon size={Math.max(13, Math.round(size * 0.61))} strokeWidth={2.25} aria-hidden="true" focusable="false" />
    </span>
  );
}
