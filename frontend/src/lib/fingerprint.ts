export function fingerprint(id: string, settings: unknown) {
  return `${id}:${JSON.stringify(settings)}`;
}
