// The sports the screens have a file for (WP17): one import and one entry per sport. A sport installed on the server
// without a file here still works, with the neutral defaults of index.js. (Its own file so that a test can serve
// another list: tests/test_web_e2e_sport_hooks.py.)

import { run } from "./run.js";
import { strength } from "./strength.js";
import { bike } from "./bike.js";
import { swim } from "./swim.js";

export const SPORT_MODULES = [run, strength, bike, swim];
