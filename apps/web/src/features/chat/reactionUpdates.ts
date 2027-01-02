export interface Reaction {
  emoji: string;
  users: { id: string; name: string }[];
}

export interface ReactionUpdate {
  session_id: string;
  message_id: string;
  reactions: Reaction[];
}

export function reactionEvent(data: unknown, session: string): data is ReactionUpdate {
  if (!data || typeof data !== 'object') return false;
  const event = data as Partial<ReactionUpdate>;
  return event.session_id === session && typeof event.message_id === 'string' && !!event.message_id
    && Array.isArray(event.reactions) && event.reactions.every(group =>
      typeof group?.emoji === 'string' && Array.isArray(group.users) && group.users.length > 0
      && group.users.every(user => typeof user?.id === 'string' && typeof user.name === 'string'));
}

export function withReactions<T extends { id: string; metadata?: { reactions?: Reaction[] } | null }>(
  rows: T[], update: ReactionUpdate,
): T[] {
  return rows.map(row => row.id === update.message_id
    ? { ...row, metadata: { ...row.metadata, reactions: update.reactions } } : row);
}

// A history request started before a socket event may still return the old metadata.
export function reactionBuffer() {
  const changes = new Map<string, ReactionUpdate>();
  return {
    remember(update: ReactionUpdate) { changes.set(update.message_id, update); },
    merge<T extends { id: string; metadata?: { reactions?: Reaction[] } | null }>(rows: T[]) {
      for (const update of changes.values()) rows = withReactions(rows, update);
      return rows;
    },
  };
}
