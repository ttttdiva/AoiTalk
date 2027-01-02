"use client";

import { useState } from "react";
import { CheckSquare, FolderOpen } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { RelatedTasksList } from "./related-tasks-section";
import { SessionResourcesSection } from "./session-resources-section";
import { useRelatedTasks, type RelatedTaskSummary } from "./use-related-tasks";
import { useSessionResources } from "./use-session-resources";
import type { ConversationMessage, ConversationSession } from "@/lib/chat-api";

/** Associated data belongs to the conversation toolbar, not the execution rail. */
export function ChatRelatedPopover({
  sessionId, session, projectName, messages, agentRunId, live = false, active = true,
  onTaskClick, onTasksChange,
}: {
  sessionId: string | null;
  session?: ConversationSession | null;
  projectName?: string | null;
  messages?: ConversationMessage[];
  agentRunId?: string | null;
  live?: boolean;
  active?: boolean;
  onTaskClick: (id: string) => void;
  onTasksChange?: (tasks: RelatedTaskSummary[]) => void;
}) {
  const [open, setOpen] = useState<"tasks" | "resources" | null>(null);
  const tasks = useRelatedTasks(sessionId, { active, polling: active && open === "tasks", onTasksChange });
  const { resources } = useSessionResources({ session, projectName, messages, agentRunId, active, live: active && open === "resources" && live });
  const buttonClass = "inline-flex h-7 shrink-0 items-center gap-1.5 rounded px-1.5 text-xs text-text-secondary hover:bg-accent hover:text-foreground data-[popup-open]:bg-accent focus-visible:ring-1 focus-visible:ring-ring";
  return <div className="flex shrink-0 items-center gap-1" data-testid="chat-related-toolbar">
    <Popover open={active && open === "tasks"} onOpenChange={value => setOpen(previous => value ? "tasks" : previous === "tasks" ? null : previous)}>
      <PopoverTrigger openOnHover delay={250} closeDelay={150} className={buttonClass} aria-label={"関連タスク " + tasks.tasks.length + "件"} title="関連タスク">
        <CheckSquare className="size-3.5" /><span className="hidden sm:inline">Task</span><span className="tabular-nums">{tasks.tasks.length}</span>
      </PopoverTrigger>
      <PopoverContent align="end" className="max-h-[min(60dvh,32rem)] w-[min(23rem,90vw)] overflow-y-auto p-0">
        <RelatedTasksList {...tasks} onTaskClick={id => { setOpen(null); onTaskClick(id); }} />
      </PopoverContent>
    </Popover>
    <Popover open={active && open === "resources"} onOpenChange={value => setOpen(previous => value ? "resources" : previous === "resources" ? null : previous)}>
      <PopoverTrigger openOnHover delay={250} closeDelay={150} className={buttonClass} aria-label={"関連リソース " + resources.length + "件"} title="関連Docs・ファイル">
        <FolderOpen className="size-3.5" /><span className="hidden sm:inline">Docs / Files</span><span className="tabular-nums">{resources.length}</span>
      </PopoverTrigger>
      <PopoverContent align="end" className="max-h-[min(60dvh,32rem)] w-[min(23rem,90vw)] overflow-y-auto p-0">
        <SessionResourcesSection session={session} projectName={projectName} messages={messages} agentRunId={agentRunId} active={active && open === "resources"} live={live} onTaskClick={id => { setOpen(null); onTaskClick(id); }} />
      </PopoverContent>
    </Popover>
  </div>;
}
