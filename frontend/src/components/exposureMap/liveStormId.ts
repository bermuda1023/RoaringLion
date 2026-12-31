// The live feeds only know NHC ids (AL092022) and JMA ids (TC2501). The API refuses anything
// else with a 422, so a synthetic or historical storm id is never sent to them.
const LIVE_STORM_ID = /^(?:[A-Z]{2}\d{6}|TC\d{1,8})$/i;

/** The id to ask the live feeds about, or null when the storm is not one they track. */
export function liveFeedStormIdOf(stormId: string | null | undefined): string | null {
  const id = (stormId ?? '').trim();
  return LIVE_STORM_ID.test(id) ? id : null;
}
