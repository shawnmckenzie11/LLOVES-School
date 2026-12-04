/**
 * MCK-615: waiting-room line visibility during Run Live Class.
 */

/**
 * @param {{
 *   celebrating?: boolean,
 *   welcomeOn?: boolean,
 *   hasPrompt?: boolean,
 *   hasLifecycleQuestion?: boolean,
 *   waitingRoom?: boolean,
 *   hasMedia?: boolean,
 *   meetOn?: boolean,
 * }} flags
 * @returns {boolean}
 */
export function shouldHideStudentWaitLine(flags) {
  const body = flags && typeof flags === "object" ? flags : {};
  return Boolean(
    body.celebrating ||
      body.welcomeOn ||
      body.hasPrompt ||
      body.hasLifecycleQuestion ||
      (!body.waitingRoom && body.hasMedia) ||
      body.meetOn
  );
}