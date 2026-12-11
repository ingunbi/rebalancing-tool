"use strict";

// Bookmarks created when the project homepage opened the demo directly.
const demoViews = new Set([
  "home", "us", "domestic", "pension", "irp", "isa",
  "plan-editor", "comparison", "order-plan", "open-orders", "exec",
]);
function openBookmarkedView() {
  if (demoViews.has(location.hash.slice(1))) {
    location.replace("./demo.html" + location.hash);
  }
}

window.addEventListener("hashchange", openBookmarkedView);
openBookmarkedView();
