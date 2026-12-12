export type RepositorySourcePayload = { repository_url: string } | { repository_path: string };

export function repositorySourcePayload(input: string): RepositorySourcePayload {
  const source = input.trim();
  if (/^https:\/\//i.test(source)) return { repository_url: source };
  return { repository_path: source };
}
