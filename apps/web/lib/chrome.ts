/** Routes that get less app chrome. The video editor wants every pixel for the
 *  preview and timeline: no shared top bar (theme and account live in the
 *  sidebar) and the sidebar starts collapsed to its icon rail. */
export const EDITOR_ROUTE = /^\/projects\/[^/]+\/video\/?$/;
