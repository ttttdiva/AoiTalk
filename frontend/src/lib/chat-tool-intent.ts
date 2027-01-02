export function resolveChatToolsRequired(
  commandCapabilities: readonly unknown[] | undefined,
  _freeModelsOnly: boolean,
): boolean | undefined {
  if (commandCapabilities?.length) return true;
  return undefined;
}
