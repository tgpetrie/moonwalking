import React from "react";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import PasswordField from "./PasswordField.jsx";

afterEach(cleanup);

test("starts hidden and toggles between hidden and shown", () => {
  render(<PasswordField label="Password" value="hunter22" onChange={() => {}} />);
  const input = screen.getByLabelText("Password");
  const toggle = screen.getByRole("button", { name: "Show password" });
  expect(input).toHaveProperty("type", "password");
  expect(toggle.getAttribute("aria-pressed")).toBe("false");

  fireEvent.click(toggle);
  expect(input).toHaveProperty("type", "text");
  expect(screen.getByRole("button", { name: "Hide password" }).getAttribute("aria-pressed")).toBe("true");

  fireEvent.click(screen.getByRole("button", { name: "Hide password" }));
  expect(input).toHaveProperty("type", "password");
});

test("the toggle never submits the form and the value is kept", () => {
  const onSubmit = vi.fn((event) => event.preventDefault());
  render(
    <form onSubmit={onSubmit}>
      <PasswordField label="New Password" autoComplete="new-password" value="abc12345" onChange={() => {}} />
    </form>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Show new password" }));
  expect(onSubmit).not.toHaveBeenCalled();
  const input = screen.getByLabelText("New Password");
  expect(input).toHaveProperty("value", "abc12345");
  expect(input.getAttribute("autocomplete")).toBe("new-password");
});

test("two fields on one form toggle independently", () => {
  render(
    <>
      <PasswordField label="Password" value="" onChange={() => {}} />
      <PasswordField label="Confirm Password" value="" onChange={() => {}} />
    </>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Show confirm password" }));
  expect(screen.getByLabelText("Confirm Password")).toHaveProperty("type", "text");
  expect(screen.getByLabelText("Password")).toHaveProperty("type", "password");
});
