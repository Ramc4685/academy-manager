# Academy discovery and web sign-in

PR: TBD

## What changed

The main CourtMastr sign-in and homepage lead to the live academy picker. Browse ten academies or search by name. New academies appear when active, and owners can hide their academy in Settings. New academies can be listed before their class page is published. Existing visibility rules stay in effect until an owner changes the listing setting.

## Deploy notes

None. Existing academy domains and BLNO login links with return paths continue to work.

## Risk / rollback

Verify legacy BLNO bookmarks and sign-in handoffs as well as generic and academy-specific sign-in. Revert to restore the former entry point and publication requirement. The listing setting saved for a new academy remains editable by its owner.
