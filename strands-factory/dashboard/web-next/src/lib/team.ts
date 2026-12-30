/** Deployment-selected portal identity. Empty defaults never select a real operator or org. */
export interface PortalIdentity {
  agentLogin?: string;
  githubOrgs?: string[];
  maintainersOrg?: string;
  maintainersTeamSlug?: string;
  /** The profile's `identity.managed_repositories` (`owner/repo`): the repos benchmarks capture from. */
  managedRepositories?: string[];
}
export let AGENT_LOGIN = "";
export const DEFAULT_TEAM_SCOPE = { orgs: [] as string[], maintainersOrg: "", maintainersTeamSlug: "" };
export const GITHUB_ORGS = DEFAULT_TEAM_SCOPE.orgs;
/** `owner/repo` values only; anything else in the config is dropped. */
export const MANAGED_REPOSITORIES: string[] = [];

/** Called once from runtime config before the portal's feature tree is mounted. */
export function configurePortalIdentity(identity: PortalIdentity = {}): void {
  AGENT_LOGIN = identity.agentLogin?.trim() ?? "";
  DEFAULT_TEAM_SCOPE.orgs.splice(0, DEFAULT_TEAM_SCOPE.orgs.length, ...(identity.githubOrgs ?? []));
  DEFAULT_TEAM_SCOPE.maintainersOrg = identity.maintainersOrg?.trim() ?? "";
  DEFAULT_TEAM_SCOPE.maintainersTeamSlug = identity.maintainersTeamSlug?.trim() ?? "";
  const repos = (identity.managedRepositories ?? []).map((r) => r.trim()).filter((r) => /^[\w.-]+\/[\w.-]+$/.test(r));
  MANAGED_REPOSITORIES.splice(0, MANAGED_REPOSITORIES.length, ...repos);
}
export function agentQueryLogin(): string {
  // Underscores are not a valid GitHub user login. Never turn an unset identity into a broad query.
  return AGENT_LOGIN || "__unconfigured__";
}
