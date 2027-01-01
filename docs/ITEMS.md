# Items: fields, sources and ids

What an item is in IceTune, for people who write apps or connectors. The exact form is in the
[client API's description](../openapi/icetune-api-v1.yaml) and the [connector SDK](../src/icetune/sdk).

## Fields

A list entry, a single item, the metadata answer and what a connector returns use **the same names with the same
meaning**. The change feed (later in F2) sends the same item as a list does, so an app needs one way to read it.

| Field | On a track | On an album | On an artist |
| --- | --- | --- | --- |
| `title` | its title | the release's title | the name |
| `artists` | its own artists, each with `name` and, when known, `mbid` | the album's artists | missing |
| `album` | the release's title | missing | missing |
| `album_artists` | the release's artists | missing | missing |
| `track_number`, `disc_number` | its place, from 1 | missing | missing |
| `year` | when that release came out | the same | missing |
| `isrcs` | the recording's, often several | missing | missing |
| `mbid` | `recording`, `track`, `release`, `release_group` | `release`, `release_group` | `artist` |
| `subtitle` | one line for people, as the source words it | the same | the same |

**Missing means not known,** never "none". IceTune sends no null, 0 or empty list for these fields, and takes a 0 from a
source as not known. Two things follow for an app: don't clear a tag you already have because an answer lacks it, and don't
show "Unknown artist" as if the source had said so.

**The metadata answer** adds what would make lists heavy: genres, licence, and later lyrics and more images.

**What IceTune cleans:** ISRCs become capitals without hyphens, MusicBrainz ids lower case. One that isn't well-formed is
dropped. In a list, a field with an impossible value is left out and the rest of the entry stays; the log says so.

## Sources

An item has one source for each connector instance that can supply it. IceTune keeps every source's own entry as it was
last seen. What an app sees of a joined item is put together from them:

- **The first source decides:** the one whose id the item has. The others only fill in what it doesn't know.
- **Album, album artists, track number, disc number and year come from one source together.** Otherwise one release's title
  could stand beside another one's number.
- **Format, `live` and `playable`** are each source's own, in `sources`. The order there is the administrator's.

## Ids

Every id is made from one source's entry: its connector, the instance and the source's own key. It is therefore the same when
IceTune's database is built again. **An id always leads to the item that its own entry is in.**

**When an instance id is used again,** old item ids never lead to another connector: they answer 409 `no-source`. With the same
connector they work again. IceTune can't tell whether that is the same source, such as the same server, so the panel asks and
offers a new id.

| What happens | Id A | Id B |
| --- | --- | --- |
| A and B are two items | A | B |
| They are joined; A was known first | the joined item, `id` A, `aliases` [B] | the same item |
| They are split again | A, `split_into` [B] | B, as before |
| A's source removes it while joined | the joined item, still `id` A, without that source | the same item |
| All sources have removed it | 410 `item-gone` | 410 `item-gone` |

So a favourite or a playlist entry that was made with B before the two were joined is right again after a split, and nothing
depends on a table of old ids that could be lost.

An app that meets an `id` other than the one it asked for, or `aliases` it has stored, puts its entries together under
`id`. An app that sees `split_into` can look at the parts; its own entry stays valid.

## How many IceTune remembers

The register holds up to 1,000,000 entries or 2 GB, whichever comes first. Above that, room is made in small pieces:

- **Entries that no source has named for longest go first,** from the instance that has most of what can go, in entries or in
  bytes, whichever there is too much of. So one connector can't push out what the others have.
- **What an app has opened stays:** every entry that was asked for by its id, played or browsed into, and joined ones. Apps may
  have stored these ids.
- **When such entries take 95 %,** new ones are refused, because they would have to leave again at once. Lists are then
  `partial` and name the instance, a list with nothing else to show answers 507 `register-full`, and the panel says so.
- A list that was begun before and has lost entries since is `partial`, too.

## Not built yet

- **Nothing is joined by itself yet.** The register can join and split, and tests cover it. What decides it comes with the
  choice of source (exact ids) and the matching ladder (F3). An ISRC alone isn't enough: the same recording is on an album and
  on a compilation, and joining those two tracks would put one of them into the wrong album.
- An item with several sources is asked at its first one only, until the fallback is built.
