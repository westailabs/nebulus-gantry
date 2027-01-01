# Gantry help

This is the user guide for Nebulus Gantry. It describes what a signed-in person
sees and does in the app.

<!-- gantry-about:start -->
Reference: about Gantry (version {{version}})
This note is reference material about Gantry. The persona's instructions take precedence, except for facts about Gantry.

Gantry is a signed-in chat app for asking questions, working with uploaded documents, and switching how the assistant answers.

Home is chat. Threads can be started, pinned, or exported from the thread list, and searched with Search or Ctrl+K. In a thread, the persona control and the Docs control are in the chat header.

Knowledge Vault is in the left sidebar. Collections can be created, and documents, spreadsheets, slides, or images up to 25 MB can be uploaded. Chat can attach a file so the next answer can use it. Attached files are saved to the Knowledge Vault and remain there if the thread is deleted. Docs puts collections in scope. If nothing is in scope, document search is unavailable for that thread.

Personas change the assistant's instructions. The persona is switched in the chat header. The persona new chats start with is chosen on Settings, opened from the gear icon. Custom personas are created and edited on the Personas page.

Settings (gear icon) holds profile details, default persona, appearance, chat display options, the active model name, and the app version. Display name changes go through an administrator.

Tasks is in the top bar and lists planned work. Creating a task, running a plan, and approving or denying a preview is limited.

Chat tools can offer a clock and a calculator. They stay off unless this instance turns them on. Settings has no chat tools switch.
<!-- gantry-about:end -->

## What Gantry is

Nebulus Gantry is a chat app. You sign in, open a thread, and talk with the
assistant. Replies stream in as they are generated. Your threads, personas, and
uploaded documents stay in this app.

The welcome line on a new chat says: "Your data stays on this device. Ask me
anything."

## Sign in and sign out

Open Gantry and sign in with your email. Use **Logout** in the top bar when you
are done.

If you cannot sign in, ask an administrator to check your account.

## Chat and threads

**Home** opens chat.

- Start a thread with **New Thread** in the left sidebar, or send a message from
  the welcome screen.
- Threads are grouped by date. Pinned threads stay at the top.
- Hover a thread to pin, unpin, export, or delete it.
- Search threads from the sidebar box, the **Search** button, or Ctrl+K
  (Cmd+K on a Mac).
- In an open thread, **Export** in the chat header can save the thread or a
  report.

The assistant sees the current thread. It does not browse the rest of your
computer.

## Knowledge Vault

The **Knowledge Vault** is the document pane in the left sidebar, under the
thread list.

1. Expand **Knowledge Vault**.
2. Create a collection with **New Collection**.
3. Choose a collection, then **Upload** a file.

Supported files: PDF, DOCX, XLSX, PPTX, TXT, CSV, PNG, JPG, WEBP, and GIF.
Each file can be up to 25 MB. Upload one file at a time. Scanned PDF pages
and images are read locally.

Limits that keep reading safe:
- Office files may contain at most 2,000 internal parts, expand to at most
  100 MB, and may not use an extreme compression ratio.
- A PDF may have at most 200 pages. Only a limited number of scanned pages
  are sent to the vision model.
- Images and rendered PDF pages are capped at 40 megapixels. Animated
  images count every reported frame toward that cap, and only the first
  frame is read.
- Extracted text is capped so a small file cannot expand into an unbounded
  document.
- Reading a file stops between pages after about 600 seconds. That time
  limit is best-effort: a page already in progress can finish afterward.

You can also attach a file from the chat box, paste an image, or drop a file
onto the message field. A file larger than 25 MB is rejected before anything
is uploaded. If a drop or paste includes several files, every oversized file
is named. A file that fails on the server does not skip the rest of that
batch; each failure is named. Attached files are saved to the Knowledge Vault and remain there
if the conversation is deleted. The upload is added to the current thread so
the next answer can use it. If that first attachment is started from the
welcome screen and fails, only the empty thread created for the attempt is
removed, and only when that thread is still untouched. The saved file is not
deleted. That upload error stays for the failed attempt, then clears when you
open another thread, return to the welcome screen, or start a new thread.
If a reply stops because that thread is gone, the chat shows an error instead
of leaving a partial answer.

Assistant replies show an image's description instead of loading the image.
Spreadsheet cells keep a stored result when one exists, including 0, false,
and blank text. If a formula has no stored result, the formula text is kept
and is not calculated. A shared formula is adjusted to its cell when that is
possible; otherwise a placeholder is kept. Data tables are not expanded.

Uploading from the vault does not put a file in the current chat by itself.
Open the thread, click **Docs** in the chat header, and select the collections
that should be in scope. The Docs button shows how many collections are selected.

When collections are in scope, answers that use those files can include
citations. If nothing relevant is found, the assistant should say so.

You can delete a document or a collection from the vault pane. Deleting a
collection also deletes the documents in it.

## Personas

A persona is a named set of instructions that shapes how the assistant answers.

- In a thread, open the persona control in the chat header. Choose **Default**,
  a shared persona, or one of **My Personas**.
- On **Settings**, **Default persona** chooses the persona new chats start with.
  You can still change persona inside a chat.
- Open the **Personas** page to create, edit, or delete your own personas. Each
  persona has a name, optional description, instructions, and a temperature
  (how varied the replies are).

Shared personas appear in the chat header for everyone. You can use them; you
edit only the personas you created.

## Settings

Open **Settings** from the gear icon in the top bar, or from your name.

On Settings you can:

- Choose the **Default persona** for new chats
- See your display name, email, and role (display name changes go through an
  administrator)
- Update your sign-in credentials
- Choose an **Appearance** theme: Gantry Dark, Light, Cyberpunk, Dracula,
  Nord, Monokai, Solarized Dark, Railscasts, or Grok Bot
- Turn chat display options on or off: always show timestamps, show usage
  counts, and show generation speed
- See the **Active Model** name
- See the app name and **Version** in **About**

## Tasks

**Tasks** is in the top bar.

The page lists planned work. You can open a task and read its plan, including
the step log and the frozen diff. Creating a task, running a plan, and
approving or denying a preview is limited. If those actions are not available
to you, ask an administrator.

Approving a preview asks for a separate confirmation after you review the
planned change.

## Chat tools

Chat tools let the assistant use a clock and a calculator during a reply.

They are **off** unless this Gantry instance turns them on. There is no chat
tools switch on Settings. When tools are off, chat works as a normal
conversation: the assistant answers from the thread, any in-scope vault
documents, and the current persona.

When tools are on, the assistant may look up the current time or evaluate a
calculation, then answer in the thread.

## What the assistant cannot do

The assistant cannot read files on your computer, run commands, or open other
apps. If it needs a file, upload that file to the Knowledge Vault and put its
collection in scope with **Docs**.
