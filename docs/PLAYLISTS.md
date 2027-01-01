# Playlists

The connector `playlists` shows M3U, PLS and XSPF playlists: music files, and radio stations or files on the internet.
Add it on the [admin panel](ADMIN.md), once for each playlist address or folder. Apps can't play entries that are addresses
yet; that is the next step of F2.

## From an address

Enter the playlist's address. IceTune reads it again when somebody looks at the list and the last time is more than 10
minutes ago. If that fails, the old entries stay, and the panel says why it failed.

- It must be the address where the playlist itself is. A redirect to another server, or from http to https, isn't followed.
- A user name and password may stand in this address. They go only to its own server.

## From files

Leave the address empty. Every playlist file in the folder `playlists` on IceTune's `extensions` volume is then a playlist:

```bash
docker compose exec icetune mkdir -p /extensions/playlists
```

```bash
docker compose cp evening.m3u icetune:/extensions/playlists/
```

Music files that a playlist names go into the same folder, or into one below it. To keep sets of playlists apart, make
folders below `playlists`, add the connector once for each, and enter the folder's name. New files show after half a minute
at most. Folders below the chosen one aren't searched for playlists.

## Which addresses and files an entry may reach

| Entry | |
| --- | --- |
| `https://radio.example.org:8000/live` | Any public server, http or https, any port except those of other services, such as 22 and 25 |
| `evening/song.mp3` in a file | A file in the folder or below it |
| `song.mp3` in a playlist from an address | The address beside the playlist's own, as in a web page |

Everything else is left out, and the others work. The panel counts at the connector what was left out and why, and the log
says it for each file:

| The panel says | What to do |
| --- | --- |
| in your home network | This address is in your home network. IceTune can't reach it in this version. If it is the address of the playlist, put the playlist file into the folder instead. For its entries there is no way yet |
| with an absolute path | Many programs write `/home/…/song.mp3` or `file:///…`. Put the music beside the playlist and write the path from there: `evening/song.mp3` |
| with a Windows path | The same for `C:\Music\song.mp3`. Write `/`, not `\`, between folders |
| outside the playlist's folder | `..` isn't allowed. Put the music into the folder |
| with a user name or password in the address | Such an address can't be used in an entry |
| that are playlists themselves or HLS streams | Entries that end in `.m3u`, `.m3u8`, `.pls` or `.xspf`. Add that playlist on its own. This version can't play HLS |
| with a letter in the server's name that IceTune can't write | `ß`, for example. IceTune would reach another server than your browser. Write the name as `xn--…`, which converters on the internet show |
| with the port of another service, that aren't http or https, with an address that can't be used | The address is wrong, or leads to this server itself or another special place |
| without an address, where the file is damaged | The file is broken there |
| over the limits | See below |

Most programs can write relative paths when they export a playlist. Often that happens by itself if it is saved beside the
music.

Links are never followed, neither for playlists nor for music. Where a server's name really leads shows only when an entry is
played. If it is the home network after all, IceTune refuses it then, and its log says so. The same goes for an `http` entry that
holds the token of a playlist with an `https` address.

## Ids, and what apps remember

Apps know an entry by where it leads: a new order, a new title or another name for the file changes nothing, and a new address
makes a new entry. An address that stands in a playlist twice is two entries. In two files it is the same one, with one title.

**If an address holds a token, its entry belongs to its playlist.** The same address in another file is then another entry, so that
nobody plays with somebody else's token. Renaming such a file makes new entries of these, and only of these.

Some addresses hold a token that changes. Parts of the query that are one for certain, such as `token=`, `sig=` and `expires=`,
don't count. **In these cases an entry becomes a new one each time the token changes,** and favourites in apps lose it:

- the token is in the path, as in `https://radio.example.org/4f9a1c/live`, or has an unusual name;
- two entries differ in nothing but their token.

Titles, artists and albums never show an address. An entry without a title gets its server's name, or the file's.

## Limits

| | |
| --- | --- |
| A playlist from an address | 2 MiB |
| A playlist file | 512 KiB |
| Entries | 10,000 in one playlist, 20,000 in one connector |
| Playlist files in a folder | 200 |
| A line | 8,192 characters; 200,000 lines |

An XSPF file with a `DOCTYPE` is refused, because it could name other files. Text is read as UTF-8 or UTF-16, and otherwise as
Windows-1252; XSPF files name their encoding themselves.
