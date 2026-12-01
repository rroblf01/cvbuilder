/*
 * CV editor.
 *
 * The form is generated from the section catalogue sent by Django. Every change updates the in-memory
 * state (state.js) and schedules an autosave (autosave.js); the server answers with the refreshed
 * recommendations (review.js). Modules only define things when imported: everything starts here.
 */

import { initAutosave } from "./autosave.js";
import { initShareLink, renderDesign } from "./design.js";
import { initForm, renderEditor } from "./form.js";
import { initOffer } from "./offer.js";
import { initPreview, refreshPreview } from "./preview.js";
import { initReview, refreshReview } from "./review.js";
import { initVersions } from "./versions.js";

initAutosave();
initForm();
initReview();
initPreview();
initShareLink();
initOffer();
initVersions();

renderEditor();
refreshReview();
renderDesign();
refreshPreview(true);  // loads the preview in the background to measure the page count
