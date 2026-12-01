import {createRoot} from "react-dom/client";
import LibraryApp from "./LibraryApp";
import "./style.css";
import "./library.css";

createRoot(document.getElementById("root")!).render(<LibraryApp/>);
