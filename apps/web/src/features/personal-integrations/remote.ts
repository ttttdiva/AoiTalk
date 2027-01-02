export const base = '/api/remote-servers';
export function enabled(settings?: Record<string,unknown>) {
  return settings?.remote_server_connection_enabled === true;
}
