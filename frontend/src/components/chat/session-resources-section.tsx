"use client";

import {
  ExternalLink,
  FileText,
  FolderOpen,
  Image as ImageIcon,
  MessageSquareText,
  Paperclip,
} from "lucide-react";
import type { ConversationMessage, ConversationSession } from "@/lib/chat-api";
import type { ChatResource } from "@/lib/chat-resource-normalizer";
import { withBasePath } from "@/lib/base-path";
import { getFileServeUrl, getImageThumbnailUrl } from "@/lib/explorer-serve-url";
import { useSessionResources } from "@/components/chat/use-session-resources";

function resourceLabel(resource: ChatResource): string {
  switch (resource.kind) {
    case "attachment":
      return "添付ファイル";
    case "file":
      return "ファイル";
    case "docs":
      return "Docs";
    case "chat_session":
      return "チャット";
    case "project":
      return "プロジェクト";
    case "app":
      return "App";
    default:
      return "リソース";
  }
}

function resourceIcon(resource: ChatResource) {
  if (resource.kind === "attachment" || resource.kind === "file") {
    return resource.mimeType?.startsWith("image/") ? (
      <ImageIcon className="size-4 shrink-0 text-primary" />
    ) : (
      <Paperclip className="size-4 shrink-0 text-primary" />
    );
  }
  if (resource.kind === "docs") return <FileText className="size-4 shrink-0 text-primary" />;
  if (resource.kind === "chat_session") {
    return <MessageSquareText className="size-4 shrink-0 text-primary" />;
  }
  return <FolderOpen className="size-4 shrink-0 text-primary" />;
}

/** The resources tab body: attachments, mentions, session links and AgentRun resource mutations. */
export function SessionResourcesSection({
  session,
  projectName,
  messages,
  agentRunId,
  active = true,
  live = false,
  onTaskClick,
}: {
  session?: ConversationSession | null;
  projectName?: string | null;
  messages?: ConversationMessage[];
  agentRunId?: string | null;
  active?: boolean;
  live?: boolean;
  onTaskClick?: (taskId: string) => void;
}) {
  const { resources } = useSessionResources({
    session,
    projectName,
    messages,
    agentRunId,
    active,
    live,
  });

  const resourceCard = (resource: ChatResource) => {
    const body = (
      <>
        {resourceIcon(resource)}
        <span className="min-w-0 flex-1">
          <span className="block truncate text-xs font-medium">{resource.name}</span>
          <span className="mt-0.5 block truncate text-[10px] text-text-secondary">
            {resourceLabel(resource)}
            {resource.operation ? ` · ${resource.operation}` : ""}
            {resource.path ? ` · ${resource.path}` : ""}
          </span>
        </span>
        {resource.href && <ExternalLink className="size-3.5 shrink-0 text-text-secondary" />}
      </>
    );
    const className =
      "flex w-full items-center gap-2 rounded-md border border-border-subtle bg-surface-slate px-3 py-2 text-left transition-colors hover:border-primary/60 hover:bg-surface-container-high";
    if (resource.kind === "attachment" && resource.path) {
      const href = getFileServeUrl(resource.path);
      const isImage = resource.mimeType?.startsWith("image/") === true;
      return (
        <a key={resource.key} href={href} target="_blank" rel="noreferrer" className={className}>
          {isImage && (
            <img
              src={getImageThumbnailUrl(resource.path, 96)}
              alt=""
              className="size-8 shrink-0 rounded object-cover"
            />
          )}
          {body}
        </a>
      );
    }
    if (resource.kind === "task" && resource.id) {
      return (
        <button
          key={resource.key}
          type="button"
          className={className}
          onClick={() => onTaskClick?.(resource.id!)}
        >
          {body}
        </button>
      );
    }
    if (resource.href) {
      return (
        <a key={resource.key} href={withBasePath(resource.href)} className={className}>
          {body}
        </a>
      );
    }
    return (
      <div key={resource.key} className={className}>
        {body}
      </div>
    );
  };

  return (
    <section className="space-y-3 px-4 py-4">
      <h3 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-text-secondary">
        セッション内リソース
        <span className="ml-1 rounded bg-surface-slate px-1.5 py-0.5 font-mono text-[10px] font-normal">
          {resources.length}
        </span>
      </h3>
      {resources.length === 0 ? (
        <p className="px-2 py-1 text-xs text-text-secondary">
          明示的に関連付けられたリソースはありません
        </p>
      ) : (
        <div className="space-y-1">{resources.map(resourceCard)}</div>
      )}
    </section>
  );
}
