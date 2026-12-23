# Saldo

Ett kontoutdrag för serverns diskutrymme.

Radarr, Sonarr och Unraid visar hur det ser ut just nu. Saldo visar vart utrymmet tog vägen: vad som kom in, vad som krympte när det byttes ut, vad som försvann och när disken är full i den här takten.

![Saldo med påhittad data](docs/saldo.png)

## Vad du ser

- **Hela servern som en mosaik**: varje film och serie är en ruta i rätt storlek. Det som krympt under perioden är grönt, det nya vitt och det lediga utrymmet tomt.
- **Ledigt nu**, skillnaden mot för en vecka sedan och en prognos (efter en veckas mätning).
- **Avstämning** för 7 dagar, 30 dagar, i år eller allt: nytt, krympt, vuxit, borttaget och övrigt. Summan går ihop på byten.
- **Tolv månader**: vad som kom in och vad som frigjordes varje månad.
- **Störst skillnad**: de titlar som krympt mest, före och efter.
- **Väntar på seedning**: filer som redan är utbytta i biblioteket men som en torrent fortfarande håller kvar. Det är därför ledigt utrymme inte alltid ökar direkt när en film byts mot en mindre.
- **Poster** per film och säsong, senaste eller största först.
- **Ledigt per disk** och hur stor del av veckan varje disk har sovit.
- **Säsonger kvar**, en egen flik: serier där någon säsong har bytts ut sedan mätningen började men inte alla, med det som tar mest plats överst.

Utrymmet mäts på Unraids arraydiskar. Cache, andra pooler, paritet och USB-stickan räknas inte. Utan tillgång till Unraids diskstatus används volymen som Radarr eller Sonarr ser.

## Vad den gör med servern

Bara läser. Saldo har ingen tillgång till mediefilerna och skickar inget som ändrar något.

En gång i timmen hämtas bibliotekslista, historik och ledigt utrymme från Radarr och Sonarr och torrentlistan från qBittorrent. Ingen av de frågorna får programmen att gå igenom filer. Diskstatus läses var femte minut ur Unraids statusfil, som ligger i minnet. Saldo väcker därför inga diskar. Att ha sidan öppen ger inga extra frågor till de andra programmen.

## Installera på Unraid

Imagen heter `ghcr.io/chix1/claudes-fun:latest`. Den är privat från början. Gör den publik under *Packages → claudes-fun → Package settings → Change visibility*, eller logga in på Unraid med `docker login ghcr.io`.

Lägg [unraid/saldo.xml](unraid/saldo.xml) i `/boot/config/plugins/dockerMan/templates-user/my-saldo.xml`. Välj sedan **saldo** under *Docker → Add Container → Template* och fyll i adresser och API-nycklar.

| Variabel | |
|---|---|
| `RADARR_URL`, `RADARR_API_KEY` | Fler instanser: `RADARR_2_URL`, `RADARR_2_API_KEY` och så vidare |
| `SONARR_URL`, `SONARR_API_KEY` | Samma sak med `SONARR_2_…` |
| `QBITTORRENT_URL`, `_USERNAME`, `_PASSWORD` | Valfritt, för *Väntar på seedning* |
| `KNOWN_POINTS` | Valfritt. Egna äldre mätningar av ledigt utrymme i GB: `2026-12-01T12:00=6500,…` |
| `POLL_MINUTES` | 60 som standard, minst 5 |
| `SPACE_PATH` | Bara utan Unraids diskstatus, och bara om fel volym visas. Sökvägen som Radarr ser den, t.ex. `/data` |

Mappen `/var/local/emhttp` monteras skrivskyddat som `/unraid` och behövs för att mäta arrayen och för *Ledigt per disk*. Där ligger även Unraids övriga statusfiler; Saldo öppnar bara `disks.ini`.

Sidan har ingen inloggning. Nå den hemifrån eller via Tailscale, inte öppet mot internet.

## Widgetar och Homepage

`/api/summary` ger ett litet, platt svar:

```yaml
- Saldo:
    href: http://SERVER:8612
    widget:
      type: customapi
      url: http://SERVER:8612/api/summary
      mappings:
        - { field: free_bytes, label: Ledigt, format: bytes }
        - { field: week_change_bytes, label: Sedan förra veckan, format: bytes }
        - { field: held_by_seeding_bytes, label: Väntar på seedning, format: bytes }
```

## Bra att veta

- Vid första starten hämtas ett års historik ur Radarr och Sonarr, lite i taget. Med ett stort bibliotek kan det ta flera minuter. Titlar som har tagits bort därifrån saknas, eftersom programmen då raderar deras historik. Från och med installationen kommer allt med.
- *Väntar på seedning* är ett minsta värde. Torrenter som Radarr och Sonarr inte känner till räknas inte, till exempel korsseedade.
- Om biblioteket plötsligt ser mer än 25 % mindre ut bokförs det först när tre avläsningar i rad säger samma sak. En tappad mapp blir alltså inte tusentals borttagna filmer.
- Alla storlekar är decimala (1 TB = 1000 GB).

## Utveckling

Typsnittet är [Inter](https://rsms.me/inter/) (SIL Open Font License), på Apple-enheter används systemets eget.

Python utan beroenden. `python -m unittest` kör testerna mot låtsasversioner av Radarr, Sonarr och qBittorrent, och `python -m tests.demo` startar sidan med påhittad data.
