import React from "react";
import { ChatPage } from "./pages/ChatPage";
import { AdminPortal } from "./pages/AdminPortal";

export const App: React.FC = () => {
  const path = window.location.pathname;
  if (path.startsWith("/admin")) {
    return <AdminPortal />;
  }
  if (path.startsWith("/embed")) {
    return <ChatPage embedMode={true} />;
  }
  return <ChatPage embedMode={false} />;
};
