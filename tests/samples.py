"""Synthetic notices in the shapes GitHub publishes. None is a real notice."""

PREAMBLE: str = """\
Before disabling any content in relation to this takedown notice, GitHub
- contacted the owners of some or all of the affected repositories to give them an opportunity to make changes.
- provided information on how to [submit a DMCA Counter Notice](https://docs.github.com/en/articles/guide-to-submitting-a-dmca-counter-notice).

To learn about when and why GitHub may process some notices this way, please visit our [README](https://github.com/github/dmca/blob/master/README.md).

---

"""

SECOND_PREAMBLE: str = """\
While GitHub did not find sufficient information to determine a valid anti-circumvention claim, we determined that this takedown notice contains other valid copyright claim(s).

---

"""

FORM: str = """\
**Are you the copyright holder or authorized to act on the copyright owner\u2019s behalf? If you are submitting this notice on behalf of a company, please be sure to use an email address on the company's domain.**

Yes, I am authorized to act on the copyright owner's behalf.

**Does your claim involve content on GitHub or npm.js?**

GitHub

**Please describe the nature of your copyright ownership or authorization to act on the owner's behalf.**

I am counsel for Acme Widgets, Inc., which owns the Roadrunner engine.
It hired me to send this notice.

**Please provide a detailed description of the original copyrighted work that has allegedly been infringed.**

The proprietary Roadrunner physics engine.

**If the original work referenced above is available online, please provide a URL.**

https://acme.example/roadrunner, and a mirror at https://mirror.example/rr.

**We ask that a DMCA takedown notice list every specific file in the repository that is infringing, unless the entire contents of the repository are infringing on your copyright. Please clearly state that the entire repository is infringing, OR provide the specific files within the repository you would like removed.**

**Based on the above, I confirm that:**

The entire repository is infringing

**Identify the full repository URL that is infringing:**

https://github.com/coyote/roadrunner-clone
https://github.com/[private]/hidden

**Do you claim to have any technological measures in place to control access to your copyrighted content? Please see our <a href="https://docs.github.com/articles/guide-to-submitting-a-dmca-takedown-notice#complaints-about-anti-circumvention-technology">Complaints about Anti-Circumvention Technology</a> if you are unsure.**

No

**If you are reporting an allegedly infringing fork, please note that each fork is a distinct repository and <i>must be identified separately</i>. Please read more about <a href="https://docs.github.com/articles/dmca-takedown-policy#b-what-about-forks-or-whats-a-fork">forks.</a> As forks may often contain different material than in the parent repository, if you believe any of the repositories or files in the forks are infringing, please list each fork URL below:**

https://github.com/wile/roadrunner-clone.git
https://github.com/Coyote/Roadrunner-Clone

**Is the work licensed under an open source license?**

No

**What would be the best solution for the alleged infringement?**

Reported content must be removed

**Do you have the alleged infringer's contact information? If so, please provide it.**

No

**I have a good faith belief that use of the copyrighted materials described above on the infringing web pages is not authorized by the copyright owner, or its agent, or the law.**

**I have taken <a href="https://www.lumendatabase.org/topics/22">fair use</a> into consideration.**

**I swear, under penalty of perjury, that the information in this notification is accurate and that I am the copyright owner, or am authorized to act on behalf of the owner, of an exclusive right that is allegedly infringed.**

**Please type your full name for your signature.**

[private]
"""

LEGACY_FORM: str = """\
**Are you the copyright owner or authorized to act on the copyright owner's behalf?**   Yes

**What work was allegedly infringed? If possible, please provide a URL:**   The Gizmo toolkit at https://gizmo.example/toolkit

**What files should be taken down? Please provide URLs for each file, or if the entire repository, the repository's URL:**

https://github.com/someone/gizmo-copy/blob/main/src/core.c

**Type (or copy and paste) the following statement: "I have a good faith belief that use of the copyrighted materials described above on the infringing web pages is not authorized by the copyright owner, or its agent, or the law. I have taken fair use into consideration."**

I have a good faith belief that use of the copyrighted materials described above on the infringing web pages is not authorized by the copyright owner, or its agent, or the law. I have taken fair use into consideration.
"""

COUNTER: str = """\
**Are you the owner of the content that has been disabled, or authorized to act on the owner\u2019s behalf?**

Yes, I am the content owner.

**Please describe the nature of your content ownership or authorization to act on the owner's behalf.**

I wrote every line of this emulator myself.

**What files were taken down? Please provide URLs for each file, or if the entire repository, the repository\u2019s URL.**

https://github.com/hobbyist/emulator

**Do you want to make changes to your repository or do you want to dispute the notice?**

Dispute the notice.
"""

FREE_FORM: str = """\
Dear GitHub Team,

We represent Globex Corporation. The repositories at https://github.com/hank/globex-tools
and www.github.com/scorpio/doomsday (also https://github.com/features/copilot, which
is not a repository) copy our software.

**Copyright Owner / Contact Info:**

Globex Corporation

Please remove them.
"""
