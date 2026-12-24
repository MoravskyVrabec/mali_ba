# Card art prompts (goods cards)

Prompts for the 15 common and 15 rare goods cards, matching the cards made so far
(`assets/Common (card images)/`, `assets/Rare (card images)/`; the image files are kept out
of git). Written 2026-12-23.

**All cards:** square, **1254 × 1254 px**, no text.

Made so far: Palm oil, Pepper, Salt, Iron work (common; 992 × 1056, to be resized: task 1),
Holy book (rare).

How to use: paste the style block for the card's type, then that good's subject line.
Attach one finished card of the same type as a style reference if the tool allows it
(a common card for commons, the Holy book for rares).

---

## Task 1 (separate): resize the four existing common cards

**Done 2026-12-23, by script** (`assets/pad_cards.py`: enlarge to 1178 × 1254, then 38 px
of the card's own paper texture on each side, fading in from the edge colour; originals
backed up in `assets/not used/… (original 992x1056).jpg`). For a new card that comes out
the wrong size: `python assets/pad_cards.py OUT_DIR CARD.jpg` (portrait cards). The prompt
below is kept in case a generator is used instead.

Do this once per existing common card (Idjo - Palm oil, Kru - Pepper, Songhai - Salt,
Tuareg - Iron work), with the card attached:

> Resize this image to exactly 1254 × 1254 pixels without stretching, cropping or changing
> the painting. First enlarge it proportionally until its longer side is 1254 pixels. Then
> add equal padding on both sides of the shorter dimension until it is also 1254 pixels.
> Fill the padding with the same plain cream watercolour paper as the image's edges,
> continuing its texture seamlessly, with no new paint, objects, border or text.

For these cards (992 × 1056) that means enlarging to about 1178 × 1254, then adding about
38 px of paper on the left and on the right.

Note: image generators often repaint an image they are given, even when asked not to.
If the result has changed, Claude can do this resize exactly with a script instead
(enlarge, then pad with the paper colour sampled from the card's edges).

---

## Style block: common goods

> A loose, delicate watercolour illustration on textured cream cold-press watercolour
> paper. A soft, irregular wash of warm sand and ochre sits behind the subject and fades
> out unevenly well before the edges, leaving plain paper all round. The subject is
> centred and fills about two thirds of the image, seen from slightly above, with soft
> natural light from the upper left and gentle cast shadows on the sand wash. Muted,
> natural colours; visible brush strokes and soft wet edges; a few scattered grains or
> fragments of the subject on the ground. Square image, 1254 × 1254 pixels. No border,
> no frame, no text, no letters, no watermark, no people.

## Style block: rare goods

> A rich, detailed watercolour illustration on textured cream cold-press watercolour
> paper. A warm sand and ochre wash sits behind the subject and fades out unevenly toward
> the edges. The subject is centred and fills about two thirds of the space inside the
> border, seen from slightly above, with warm light from the upper left, deep saturated
> colour and fine surface detail, so it reads as precious. Around the whole image runs a
> border of West African cast-gold beads (Akan / Baule style): spindle-shaped gold beads,
> each with a raised spiral boss in its middle, alternating with small round gold spacer
> beads, the chain curving smoothly round each corner. The border is about 22 pixels wide
> and sits about 20 pixels in from every edge, with a thin strip of plain cream paper
> outside it. Square image, 1254 × 1254 pixels. No text, no letters, no watermark,
> no people.

---

## Subjects: common goods (11 still to make)

| Culture – good | Subject line |
|---|---|
| Akan – Kente cloth | A neat stack of folded kente cloth: narrow strip-woven bands sewn edge to edge, bold geometric blocks and zigzags in golden yellow, green, red and black. |
| Arab – Camels | Two dromedary camels (one hump each), one standing and one resting on its folded legs, with simple rope halters and a striped wool saddle blanket. |
| Dagbani-Mossi – Horses | Two slender West African horses, one with a decorated red leather bridle with tassels and a striped saddle cloth. |
| Dogon – Onions/tobacco | Woven baskets heaped with small purple-red Dogon shallots, beside a bundle of dried golden-brown tobacco leaves tied with string. |
| Fulani – Cattle | Two red-brown zebu cattle with humps and very long, upswept lyre-shaped horns, standing on dry ground. |
| Hausa – Kola nuts | A heap of kola nuts, some pink-red and some cream, a few split in half, on large green leaves in a shallow calabash bowl. |
| Mande/Bambara – Millet | A woven basket heaped with small grey-gold pearl-millet grain, with a few long cylindrical millet seed heads laid beside it. |
| Senoufo – Brass jewelry | Cast brass jewellery laid out together: heavy open bracelets, rings and a pendant with fine raised spiral and line patterns, warm yellow metal. |
| Wolof – Cassava/peanuts | A woven basket of peanuts in their shells with a few shelled red-skinned peanuts beside it, and two long brown cassava roots, one cut open to show white flesh. |
| Yoruba – Ivory | Two curved raw elephant tusks, creamy white with a faint grain, lying side by side. |
| Zarma – Cotton | Raw white cotton bolls on dry brown stems, beside a folded strip-woven cotton cloth in white and indigo stripes and a wooden spindle of spun thread. |

## Subjects: rare goods (14 still to make)

| Culture – rare, valuable good | Subject line |
|---|---|
| Tuareg – Silver cross | A Tuareg silver cross of Agadez: a flat silver pendant with a ring at the top, a lozenge body and pointed side arms, finely engraved, hanging from a braided leather cord. |
| Dogon – Dogon mask | A Dogon kanaga mask: a carved wooden face with deep-set rectangular eyes and a tall superstructure shaped like a double-barred cross, painted in white, black and red, with a fringe of dyed fibre. |
| Fulani – Wedding blanket | A Fulani wool wedding blanket (arkilla kerka), partly folded: long white strip-woven wool with rows of black and red triangles, diamonds and zigzags. |
| Zarma – Silver headdress | A woman's silver headdress: a band of silver discs and filigree beads with small silver pendants and coins hanging from it, resting on folded indigo cloth. |
| Akan – Gold weight | A group of small Akan brass gold weights cast as animals, birds and geometric shapes, beside a small brass balance scale and a tiny brass spoon. |
| Wolof – Gold necklace | A Senegalese gold filigree necklace: a large openwork filigree pendant of fine gold wire on a gold chain, with smaller filigree beads. |
| Dagbani-Mossi – Bronze bracelet | A heavy cast bronze armlet with raised studs and bands of relief pattern, dark bronze with a greenish patina where it is worn. |
| Arab – Bronze incense burner | A Saharan brass incense burner: a round bowl on a small footed stand with a domed lid pierced with geometric openwork, thin wisps of smoke rising. |
| Yoruba – Ivory bracelet | A carved ivory armlet from Owo: a thick cylinder of creamy ivory carved in deep relief with figures and interlace, small ivory pendants hanging from its rim. |
| Mande/Bambara – Chiwara | A Bambara chiwara headdress: a carved dark wooden antelope with tall swept-back horns and a zigzag openwork mane, mounted on a small woven basketry cap. |
| Senoufo – Kora | A kora harp-lute: a large round calabash body covered in stretched cowhide with brass tacks, a long straight hardwood neck and many strings rising to a tall notched bridge. |
| Kru – Kru boat | A Kru surf canoe: a long, narrow wooden dugout with raised, slightly upturned ends and two wooden paddles inside, drawn up on a sandy beach with small waves (no outrigger, no sail). |
| Idjo – Coral necklace | A heavy multi-strand necklace of red coral beads in the Niger Delta style, gathered by three large round gold-coloured beads at the front. |
| Songhai – Gold crown | A gold royal headpiece for the Songhai court: a cylindrical gold crown with granulated and filigree decoration, small domes and hanging gold pendants, resting on a folded indigo turban cloth. |

Notes on the rare subjects:
- The reference photos in `assets/Rare (examples)/` are only partly right for some goods
  (a Chinese-style censer for the incense burner, an outrigger canoe for the Kru boat, a
  Senufo-style mask for the Dogon mask), so these lines describe the objects directly.
- The Zarma headdress and the Songhai crown have no single well-known historical form;
  the lines above are plausible West African designs, so adjust them freely.
- The kora is usually a Mande (Mandinka) instrument; the game gives it to the Senoufo
  of Sikasso, so the line simply shows a kora.
