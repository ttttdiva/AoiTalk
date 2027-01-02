"use client";

import { BaseEdge, Handle, Position, type Edge, type EdgeProps, type Node, type NodeProps } from "@xyflow/react";
import type { ReactNode } from "react";

export type AgentMapNodeData = { content: ReactNode; className: string; testId?: string; style?: React.CSSProperties };
export type AgentMapFlowNode = Node<AgentMapNodeData, "agentMap">;

/** Every map element is a plain box; the hidden handles only anchor the fixed-path edges. */
export function AgentMapNode({ data }: NodeProps<AgentMapFlowNode>) {
  return <div className={data.className} data-testid={data.testId} style={data.style}>
    <Handle type="target" position={Position.Left} isConnectable={false} />
    {data.content}
    <Handle type="source" position={Position.Right} isConnectable={false} />
  </div>;
}

export type AgentMapEdgeData = { path: string; kind: "next" | "flow" | "entry" };
export type AgentMapFlowEdge = Edge<AgentMapEdgeData, "agentPath">;

/** Edges mean a fixed order, so their geometry comes from the layout, not from the handles. */
export function AgentMapEdge({ data, markerEnd, style }: EdgeProps<AgentMapFlowEdge>) {
  if (!data) return null;
  return <BaseEdge path={data.path} markerEnd={markerEnd} style={style} interactionWidth={0} />;
}

export const agentMapNodeTypes = { agentMap: AgentMapNode };
export const agentMapEdgeTypes = { agentPath: AgentMapEdge };
