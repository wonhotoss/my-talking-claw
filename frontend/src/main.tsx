import { createElement } from "react";
import { createRoot } from "react-dom/client";
import { app_shell } from "./app";
import { load_face_parts } from "./face_parts";
import "./styles.css";

const root_element = document.getElementById("root");

if (!root_element) {
  throw new Error("root element was not found");
}

// The drawn face, if this device has one, is known before the first render, so
// the kiosk never shows the built-in face for a moment and then swaps it.
void load_face_parts().then((face_parts) =>
  createRoot(root_element).render(createElement(app_shell, { face_parts })),
);
