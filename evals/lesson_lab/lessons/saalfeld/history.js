// The years the picture goes by. history.test.mjs holds them against each other and against what the lesson says.

/** Who really had the town, as far as anybody knows: from, to, whose colour. */
export const OWNERS = [[1000, 1012, "king"], [1012, 1056, "ezzo"], [1056, 1188, "cologne"], [1188, 1198, "king"], [1198, 1208, "unknown"], [1208, 1389, "counts"], [1389, 1400, "wettin"]];

/** The pledge, and the sale that ended it. */
export const [PLEDGED, SOLD] = [1208, 1389];

/**
 * The kings from the pledge to the sale: since when each was the one who counted, the name, the cloak, the hair, whether
 * bearded. Otto IV loses the crown to Frederick II step by step from 1212; from 1250 to 1273 several claim it at once.
 */
export const KINGS = [
  [1208, "Du: Otto", "#d8431f", "#d9a441", true],
  [1215, "Friedrich II.", "#e2a412", "#b5532a", false],
  [1250, null],
  [1273, "Rudolf", "#c98f1c", "#7a6a55", false],
  [1292, "Adolf", "#e8bb4a", "#3f2d20", true],
  [1298, "Albrecht", "#d69b2c", "#6b4a2c", false],
  [1308, "Heinrich VII.", "#e2a412", "#a8652c", true],
  [1314, "Ludwig", "#cf9420", "#4a3324", true],
  [1347, "Karl IV.", "#e8b23a", "#33241a", true],
  [1378, "Wenzel", "#dba32e", "#d0a45a", true],
];

/** A mark of silver in Cologne, in grams; the density of silver in kilograms a litre; what a grown man weighs. */
export const [MARK, SILVER, MAN] = [233.8, 10.5, 75];
