import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { takeKeyFromAddress } from "./api";
import "./styles.css";

takeKeyFromAddress();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
