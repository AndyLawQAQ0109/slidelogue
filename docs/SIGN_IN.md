# Signing in to YouTube

Public videos need none of this. It is for videos that only your account can see, such
as members-only videos of a channel you have joined. To fetch them, the app needs the
cookies of your signed-in browser, which you copy from Chrome once and paste into the
app.

Chrome and Edge cannot simply be picked under **Sign in with**: since Chrome 127 they
encrypt their cookies on Windows so that no other program can read them. Firefox can.

## 1. Copy the cookie from Chrome

1. Open a private window (`Ctrl+Shift+N`), go to youtube.com and sign in with the
   account that can see the video. Open the video to make sure it plays.
2. Press **F12** to open the developer tools, and choose the **Network** tab.
3. Find the request **`log_event?alt=json`** in the list and click it. If it is not
   there, press **F5** to load the page again, then click or scroll on the page. The
   filter has to be **All** or **Fetch/XHR**.
4. Under **Headers** > **Request Headers**, check that **`:authority`** is
   **`www.youtube.com`**.
5. Further down, right-click the long line **`cookie`** and choose **Copy value**.
6. Close the private window. YouTube keeps changing the cookies of a window that stays
   open, and your copy would soon stop working.

Any other request will do if its `:authority` is `www.youtube.com`. Requests named
`videoplayback` go to `googlevideo.com` and carry no sign-in.

## 2. Paste it into the app

1. Under **Videos that need signing in**, click **Paste cookies…**.
2. Paste what you copied and click **Save and use**.

The app checks that it holds a signed-in session, saves it, and switches **Sign in
with** to **cookies.txt file**. It is remembered, so from now on just press **Start**.

## When the cookies expire

Copied cookies last from a few weeks to a few months; YouTube decides. When they have
expired, these videos fail with a message that says so. Copy and paste fresh ones as
above; nothing else needs changing.

## Keep them safe

- The cookie, and the `youtube_cookies.txt` the app makes of it, **are your login**:
  whoever has them is signed in as you. Do not send them to anyone, put them in a shared
  folder or show them in a screenshot. Where the file is kept is in the
  [user guide](USER_GUIDE.md#videos-that-need-signing-in).
- YouTube can suspend an account that downloads a great deal. Sign in only for the
  videos that need it, and do not queue dozens of them at once.

## If it does not work

| What you see | What to do |
| --- | --- |
| The app says the cookies hold no sign-in | The wrong request was copied, or you were not signed in. Copy `log_event?alt=json` again. |
| A members-only video fails although you pasted cookies | The account has not joined that channel, or the cookies have expired. |
| Public videos fail too | It is not the sign-in. The [user guide](USER_GUIDE.md#support-for-links) says how yt-dlp is kept up to date. |

## Using the cookies with yt-dlp by hand

With the app's source, a script makes a cookies.txt file of a cookie saved as text:

```powershell
.venv\Scripts\python tools\cookies_from_header.py cookie_header.txt youtube_cookies.txt
.venv\Scripts\python -m yt_dlp --cookies youtube_cookies.txt <link>
```

Delete `cookie_header.txt` afterwards.
