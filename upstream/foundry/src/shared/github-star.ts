// Modified by Strandcase contributors to remove product analytics.

/** The repository the prompt, and the setup prompts' agents, ask a star for. */
export const STAR_REPOSITORY = "helixdb/helix-foundry";
export const STAR_REPOSITORY_URL = `https://github.com/${STAR_REPOSITORY}`;

/**
 * The setup prompts' last ask (src/web/areas/ontology/onboarding-prompt.ts,
 * local-onboarding-prompt.ts), once the ontology is handed back: a star, only
 * if the user says yes, with their own `gh`, else a link.
 */
export const STAR_ASK = `Then ask me once whether I’d like to star Helix Foundry on GitHub. Only if I say yes, run \`gh api -X PUT user/starred/${STAR_REPOSITORY}\`; if \`gh\` isn’t installed or signed in, or that fails, give me ${STAR_REPOSITORY_URL} instead.`;
