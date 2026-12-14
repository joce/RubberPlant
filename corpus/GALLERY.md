# RubberPlant 67-Archetype Botanical Corpus Gallery

Visual catalog of all **67 parametric botanical archetypes** across 11 categories (`45 train / 11 val / 11 test`, `split_version = 2`).
Each family includes:

1. **4-POV Contact Sheet** (`1024×1024` 4-view grid with header banner: `FRONT`, `SIDE +90`, `3/4 ISO`, `TOP`, seed `0`)
2. **Foliage / Organ Detail Plate** (`1024×550` two-panel macro closeup)
3. **Botanical Reference Plate** compiled exclusively from freely licensed Wikimedia Commons photography — see [gallery/ATTRIBUTIONS.md](./gallery/ATTRIBUTIONS.md) for complete per-panel photographer credits, licenses, and source links.

## Category Index

| Category | Count | Archetypes |
| --- | ---: | --- |
| [**1. Conifers**](#1-conifers-7) | 7 | [`conifer_columnar_cypress`](./archetypes/conifer_columnar_cypress.rp), [`conifer_layered_cedar`](./archetypes/conifer_layered_cedar.rp), [`conifer_whorled_spruce`](./archetypes/conifer_whorled_spruce.rp), [`conifer_windswept_pine`](./archetypes/conifer_windswept_pine.rp), [`conifer_sugar_pine`](./archetypes/conifer_sugar_pine.rp), [`conifer_drooping_larch`](./archetypes/conifer_drooping_larch.rp), [`conifer_pyramidal_fir`](./archetypes/conifer_pyramidal_fir.rp) |
| [**2. Broadleaf Trees**](#2-broadleaf-trees-6) | 6 | [`broadleaf_crowned_maple`](./archetypes/broadleaf_crowned_maple.rp), [`broadleaf_flattop_acacia`](./archetypes/broadleaf_flattop_acacia.rp), [`broadleaf_slender_birch`](./archetypes/broadleaf_slender_birch.rp), [`broadleaf_spreading_oak`](./archetypes/broadleaf_spreading_oak.rp), [`broadleaf_multistem_alder`](./archetypes/broadleaf_multistem_alder.rp), [`broadleaf_orchard_apple`](./archetypes/broadleaf_orchard_apple.rp) |
| [**3. Weeping & Trailing Plants**](#3-weeping--trailing-plants-6) | 6 | [`weeping_cherry_blossom`](./archetypes/weeping_cherry_blossom.rp), [`weeping_forsythia`](./archetypes/weeping_forsythia.rp), [`weeping_hanging_ivy`](./archetypes/weeping_hanging_ivy.rp), [`weeping_willow_canopy`](./archetypes/weeping_willow_canopy.rp), [`weeping_trailing_jasmine`](./archetypes/weeping_trailing_jasmine.rp), [`weeping_pergola_wisteria`](./archetypes/weeping_pergola_wisteria.rp) |
| [**4. Shrubs & Hedges**](#4-shrubs--hedges-6) | 6 | [`shrub_box_hedge`](./archetypes/shrub_box_hedge.rp), [`shrub_clipped_dome`](./archetypes/shrub_clipped_dome.rp), [`shrub_woody_bush`](./archetypes/shrub_woody_bush.rp), [`shrub_zigzag_bramble`](./archetypes/shrub_zigzag_bramble.rp), [`shrub_prostrate_juniper`](./archetypes/shrub_prostrate_juniper.rp), [`shrub_flowering_azalea`](./archetypes/shrub_flowering_azalea.rp) |
| [**5. Palms & Rosettes**](#5-palms--rosettes-6) | 6 | [`palm_agave_rosette`](./archetypes/palm_agave_rosette.rp), [`palm_curved_coconut`](./archetypes/palm_curved_coconut.rp), [`palm_cycad_crown`](./archetypes/palm_cycad_crown.rp), [`palm_fan_palmetto`](./archetypes/palm_fan_palmetto.rp), [`palm_dragon_tree`](./archetypes/palm_dragon_tree.rp), [`palm_banana_clump`](./archetypes/palm_banana_clump.rp) |
| [**6. Ferns**](#6-ferns-6) | 6 | [`fern_arching_sword`](./archetypes/fern_arching_sword.rp), [`fern_bipinnate_bracken`](./archetypes/fern_bipinnate_bracken.rp), [`fern_coiled_fiddlehead`](./archetypes/fern_coiled_fiddlehead.rp), [`fern_tree_fern`](./archetypes/fern_tree_fern.rp), [`fern_maidenhair`](./archetypes/fern_maidenhair.rp), [`fern_hartstongue_rosette`](./archetypes/fern_hartstongue_rosette.rp) |
| [**7. Grasses & Reeds**](#7-grasses--reeds-6) | 6 | [`grass_cattail_reed`](./archetypes/grass_cattail_reed.rp), [`grass_drooping_wheat`](./archetypes/grass_drooping_wheat.rp), [`grass_ornamental_tuft`](./archetypes/grass_ornamental_tuft.rp), [`grass_whorled_bamboo`](./archetypes/grass_whorled_bamboo.rp), [`grass_tussock_sedge`](./archetypes/grass_tussock_sedge.rp), [`grass_papyrus_umbel`](./archetypes/grass_papyrus_umbel.rp) |
| [**8. Flowers & Inflorescences**](#8-flowers--inflorescences-6) | 6 | [`flower_bell_raceme`](./archetypes/flower_bell_raceme.rp), [`flower_daisy_capitulum`](./archetypes/flower_daisy_capitulum.rp), [`flower_orchid_stem`](./archetypes/flower_orchid_stem.rp), [`flower_tulip_cluster`](./archetypes/flower_tulip_cluster.rp), [`flower_lupine_spike`](./archetypes/flower_lupine_spike.rp), [`flower_compound_umbel`](./archetypes/flower_compound_umbel.rp) |
| [**9. Fruiting Shrubs, Vines & Herbs**](#9-fruiting-shrubs-vines--herbs-6) | 6 | [`fruit_berry_bush`](./archetypes/fruit_berry_bush.rp), [`fruit_legume_vine`](./archetypes/fruit_legume_vine.rp), [`fruit_strawberry_runner`](./archetypes/fruit_strawberry_runner.rp), [`fruit_tomato_shoot`](./archetypes/fruit_tomato_shoot.rp), [`fruit_currant_herb`](./archetypes/fruit_currant_herb.rp), [`fruit_trailing_gourd`](./archetypes/fruit_trailing_gourd.rp) |
| [**10. Root Systems**](#10-root-systems-6) | 6 | [`root_branching_rhizome`](./archetypes/root_branching_rhizome.rp), [`root_buttress_surface`](./archetypes/root_buttress_surface.rp), [`root_deep_taproot`](./archetypes/root_deep_taproot.rp), [`root_fibrous_mat`](./archetypes/root_fibrous_mat.rp), [`root_tuberous_stock`](./archetypes/root_tuberous_stock.rp), [`root_aerial_prop`](./archetypes/root_aerial_prop.rp) |
| [**11. Bonsai & Desert Trees**](#11-bonsai--desert-trees-6) | 6 | [`bonsai_cascade_cliff`](./archetypes/bonsai_cascade_cliff.rp), [`bonsai_windswept_pine`](./archetypes/bonsai_windswept_pine.rp), [`desert_opuntia_pads`](./archetypes/desert_opuntia_pads.rp), [`desert_saguaro_cactus`](./archetypes/desert_saguaro_cactus.rp), [`desert_baobab_tree`](./archetypes/desert_baobab_tree.rp), [`desert_gnarled_olive`](./archetypes/desert_gnarled_olive.rp) |

---

## 1. Conifers (7)

### #01 [`conifer_columnar_cypress`](./archetypes/conifer_columnar_cypress.rp) (`train`) — Hero Italian Columnar Cypress (Scale-Foliage Plumes)

Plush Tuscan Italian cypress (*Cupressus sempervirens*) with short bare woody ankle, 24 tightly-stacked stochastic whorls of steep fastigiate limbs, and 34.2k densely forked 3D Cupressaceae scale-foliage spriglets forming soft flame-tufted vertical plumes tapering cleanly to a feathery apex.

![#01 conifer_columnar_cypress](./gallery/4pov/01_conifer_columnar_cypress.webp)

![#01 conifer_columnar_cypress foliage detail](./gallery/detail/01_conifer_columnar_cypress.webp)

![#01 conifer_columnar_cypress botanical references (Cupressus sempervirens)](./gallery/refs/01_conifer_columnar_cypress.webp)

### #02 [`conifer_layered_cedar`](./archetypes/conifer_layered_cedar.rp) (`train`) — Hero Cedar of Lebanon (*Cedrus libani*, 3D Needle Shelves)

Monumental tabular Cedar of Lebanon (*Cedrus libani*) with stout smooth-GC tapered trunk, staggered asymmetric sweeping horizontal boughs visible underneath, a broad flat-topped mature crown plateau (`9.12 × 10.79`), and 32.9k true 3D short upward-bristling cedar needle rosettes carpeting the upper surface of every horizontal shelf.

![#02 conifer_layered_cedar](./gallery/4pov/02_conifer_layered_cedar.webp)

![#02 conifer_layered_cedar foliage detail](./gallery/detail/02_conifer_layered_cedar.webp)

![#02 conifer_layered_cedar botanical references (Cedrus libani)](./gallery/refs/02_conifer_layered_cedar.webp)

### #03 [`conifer_whorled_spruce`](./archetypes/conifer_whorled_spruce.rp) (`train`) — Hero Colorado Blue Spruce (3D needles)

Full-to-the-ground shaggy pyramidal Colorado blue spruce with 17 tightly-stacked irregular whorls, ground-hugging basal skirt, and 25.8k true 3D cylindrical bottle-brush needles.

![#03 conifer_whorled_spruce](./gallery/4pov/03_conifer_whorled_spruce.webp)

![#03 conifer_whorled_spruce foliage detail](./gallery/detail/03_conifer_whorled_spruce.webp)

![#03 conifer_whorled_spruce botanical references (Picea pungens)](./gallery/refs/03_conifer_whorled_spruce.webp)

### #04 [`conifer_windswept_pine`](./archetypes/conifer_windswept_pine.rp) (`train`) — Hero Killbear Windswept Coastal Pine (3D Needles)

Iconic Killbear Park / Georgian Bay windswept white pine (*Pinus strobus*): curved smooth-GC coastal trunk rising off the rock, exposed weathered bare windward deadwood twigs stripped clean on the upwind side, stacked parallel 3D leeward banner limbs soaring downwind with airy sky bands, and feathery upturned 3D pine-needle fascicle plumes (`5.75 × 7.38`).

![#04 conifer_windswept_pine](./gallery/4pov/04_conifer_windswept_pine.webp)

![#04 conifer_windswept_pine foliage detail](./gallery/detail/04_conifer_windswept_pine.webp)

![#04 conifer_windswept_pine botanical references (Pinus strobus)](./gallery/refs/04_conifer_windswept_pine.webp)

### #05 [`conifer_sugar_pine`](./archetypes/conifer_sugar_pine.rp) (`train`) — Hero Sugar Pine (New — 3D needles)

Stately Sugar Pine (*Pinus lambertiana*) with tall smooth bare lower trunk, dead lower snag stub, open-tiered horizontal sweeping limbs, 3D pine-needle fascicle tufts, and pendulous brown cones.

![#05 conifer_sugar_pine](./gallery/4pov/05_conifer_sugar_pine.webp)

![#05 conifer_sugar_pine foliage detail](./gallery/detail/05_conifer_sugar_pine.webp)

![#05 conifer_sugar_pine botanical references (Pinus lambertiana)](./gallery/refs/05_conifer_sugar_pine.webp)

### #06 [`conifer_drooping_larch`](./archetypes/conifer_drooping_larch.rp) (`val`) — Hero Golden Drooping Larch (*Larix decidua*, 3D Needle Rosettes)

Iconic golden autumn European/Japanese larch (*Larix decidua* / *L. kaempferi*) with tall slender arrow-straight smooth-GC tapered trunk visible through airy golden lace, 18 asymmetric staggered whorls of horizontal-sweeping catenary boughs curling gracefully upward at their feathery outer tips, long wispy vertical pendulous golden curtains hanging beneath every bough via gravity tropism, and 22.3k true 3D golden-yellow & warm-amber brachyblast needle rosettes (`9.76 × 6.59`).

![#06 conifer_drooping_larch](./gallery/4pov/06_conifer_drooping_larch.webp)

![#06 conifer_drooping_larch foliage detail](./gallery/detail/06_conifer_drooping_larch.webp)

![#06 conifer_drooping_larch botanical references (Larix decidua)](./gallery/refs/06_conifer_drooping_larch.webp)

### #07 [`conifer_pyramidal_fir`](./archetypes/conifer_pyramidal_fir.rp) (`test`) — Hero Balsam Fir (3D needles)

Crisp boreal Balsam Fir (*Abies balsamea*) spire with a short bare lower stem, densely tiered horizontal-to-upturned whorls, 18.3k true 3D 2-ranked comb needles, and upright resinous upper-crown cones.

![#07 conifer_pyramidal_fir](./gallery/4pov/07_conifer_pyramidal_fir.webp)

![#07 conifer_pyramidal_fir foliage detail](./gallery/detail/07_conifer_pyramidal_fir.webp)

![#07 conifer_pyramidal_fir botanical references (Abies balsamea)](./gallery/refs/07_conifer_pyramidal_fir.webp)


---

## 2. Broadleaf Trees (6)

### #08 [`broadleaf_crowned_maple`](./archetypes/broadleaf_crowned_maple.rp) (`train`) — Hero Autumn Sugar Maple (*Acer saccharum*, 11-Point Canadian-Flag Leaves)

Monumental autumn Sugar Maple (*Acer saccharum*) with root-flared smooth-GC dark trunk rising through a natural multi-tiered ascending V-crotch, true 3D decussate opposite branching with seamless smooth-GC limbs (`94` GCs), a broad-shouldered rounded-ovoid billowing flame canopy (`10.24 × 9.00`, crimson-red summit → fiery autumn orange mid-crown → sunlit golden-orange lower skirt with subtle shaded green depth), and **2,406 iconic 22-vertex, 11-point Canadian-flag Sugar Maple leaf polygons** (2 basal corner points, two 3-pointed wide lateral lobes, deep U-sinuses, 3-pointed tall central crown lobe, and slender visible petioles).

![#08 broadleaf_crowned_maple](./gallery/4pov/08_broadleaf_crowned_maple.webp)

![#08 broadleaf_crowned_maple foliage detail](./gallery/detail/08_broadleaf_crowned_maple.webp)

![#08 broadleaf_crowned_maple botanical references (Acer saccharum)](./gallery/refs/08_broadleaf_crowned_maple.webp)

### #09 [`broadleaf_flattop_acacia`](./archetypes/broadleaf_flattop_acacia.rp) (`train`) — Hero Umbrella Thorn Acacia (*Acacia tortilis*, Paired Thorns & Oblong Bipinnate Leaflets)

Iconic East African Serengeti Umbrella Thorn Acacia (*Vachellia* / *Acacia tortilis*) with leaning sinuous root-flared smooth-GC dark trunk and lower deadwood stub terminating into a deliquescent 5-limb asymmetric gnarled Y-vase chandelier (100% seamless width-matched `StartGC` wood, open underneath to ~60% height), flattening seamlessly into one wide, flat-bottomed, gently-convex parasol roof (`6.41 × 13.69`) carpeted with **~11.3k chubby blunt-rounded oblong bipinnate `ContourFlat` leaflets** AND bristling at every woody twig node with **~1,060 razor-sharp paired stipular V-thorns** with dark basal stipule knots.

![#09 broadleaf_flattop_acacia](./gallery/4pov/09_broadleaf_flattop_acacia.webp)

![#09 broadleaf_flattop_acacia foliage detail](./gallery/detail/09_broadleaf_flattop_acacia.webp)

![#09 broadleaf_flattop_acacia botanical references (Acacia tortilis)](./gallery/refs/09_broadleaf_flattop_acacia.webp)

### #10 [`broadleaf_slender_birch`](./archetypes/broadleaf_slender_birch.rp) (`train`) — Hero European Silver Birch (*Betula pendula*, Serrated Deltoid Leaves)

Graceful, airy European Silver Birch (*Betula pendula*) with slender root-flared seamless smooth-GC trunk rising ~20% bare (`10.68 × 7.39`), 7 staggered asymmetric whorls of ascending limbs building an irregular multi-plumed ovoid-pyramidal spire, airy outward/upward leafy birch sprays combined with smoothly arching parabolic pendulous weeping tassels, and **2,889 botanically authentic alternate 18-vertex serrated *Betula pendula* leaves** (straight truncate-deltoid base, 4 sharp forward-pointing saw-teeth per side, drawn-out acuminate apex, and slender visible green petiole) on slender dark weeping twigs.

![#10 broadleaf_slender_birch](./gallery/4pov/10_broadleaf_slender_birch.webp)

![#10 broadleaf_slender_birch foliage detail](./gallery/detail/10_broadleaf_slender_birch.webp)

![#10 broadleaf_slender_birch botanical references (Betula pendula)](./gallery/refs/10_broadleaf_slender_birch.webp)

### #11 [`broadleaf_spreading_oak`](./archetypes/broadleaf_spreading_oak.rp) (`train`) — Hero Field Oak (*Quercus*, Deeply-Lobed Rounded Leaves & Smooth GC Wood)

Tall, broad-crowned sunlit field oak (`8.83 × 9.97`) with root-flared sinuous smooth-GC trunk, gnarled 3-tier seamless `StartGC` spreading scaffold limbs (zero stepped cylinder ledges), and billowing cauliflower foliage clouds of **2,430 botanically sculpted 24-vertex deeply-lobed rounded *Quercus* oak leaves** (cuneate wedge base, 3 pairs of smooth rounded thumb lobes, deep sinuses, rounded apical lobe) arranged in authentic 5-leaf terminal rosettes.

![#11 broadleaf_spreading_oak](./gallery/4pov/11_broadleaf_spreading_oak.webp)

![#11 broadleaf_spreading_oak foliage detail](./gallery/detail/11_broadleaf_spreading_oak.webp)

![#11 broadleaf_spreading_oak botanical references (Quercus robur)](./gallery/refs/11_broadleaf_spreading_oak.webp)

### #12 [`broadleaf_multistem_alder`](./archetypes/broadleaf_multistem_alder.rp) (`val`) — Hero Multi-Stem Black Alder (*Alnus glutinosa*, Emarginate Obovate Leaves & Cones)

Rugged, low-branched multi-stem Black Alder (*Alnus glutinosa*) with 3 tightly-bundled unequal root-flared seamless `StartGC` dark trunks rising directly from `y = 0` (`9.67 × 7.15`), low horizontal-to-upturned sturdy limbs starting near ground level, craggy irregular broad-pyramidal silhouette with occasional weathered bare outer twigs, tiny dark woody alder strobile cones, and **2,667 botanically authentic alternate 20-vertex *Alnus glutinosa* leaves** (cuneate wedge base, broad rounded obovate blade, scalloped margins, iconic indented *emarginate* apical notch, and slender visible green petiole).

![#12 broadleaf_multistem_alder](./gallery/4pov/12_broadleaf_multistem_alder.webp)

![#12 broadleaf_multistem_alder foliage detail](./gallery/detail/12_broadleaf_multistem_alder.webp)

![#12 broadleaf_multistem_alder botanical references (Alnus glutinosa)](./gallery/refs/12_broadleaf_multistem_alder.webp)

### #13 [`broadleaf_orchard_apple`](./archetypes/broadleaf_orchard_apple.rp) (`test`) — Hero Gnarled Orchard Apple (*Malus domestica*, Finely-Serrated Oval Leaves & Smooth GC Wood)

Low-crotched sprawling gnarled orchard apple tree (`4.94 × 7.99`) with root-flared leaning trunk, 7 sweeping asymmetrical seamless `StartGC` scaffold boughs (zero stepped cylinder joints), lively upright water-sprouts, **2,751 botanically sculpted 18-vertex finely-serrated plump oval *Malus domestica* leaves** with slender petioles, and abundant hanging red pinched `!(0)` apples.

![#13 broadleaf_orchard_apple](./gallery/4pov/13_broadleaf_orchard_apple.webp)

![#13 broadleaf_orchard_apple foliage detail](./gallery/detail/13_broadleaf_orchard_apple.webp)

![#13 broadleaf_orchard_apple botanical references (Malus domestica)](./gallery/refs/13_broadleaf_orchard_apple.webp)


---

## 3. Weeping & Trailing Plants (6)

### #14 [`weeping_cherry_blossom`](./archetypes/weeping_cherry_blossom.rp) (`train`) — Hero Blossoming Cherry Tree (*Prunus × yedoensis* Sakura, 5-Notched-Petal Umbels)

Peak full-bloom Yoshino sakura (`6.58 × 8.91`) with slender dark-bark seamless smooth-GC trunk and wide spreading umbrella limbs (`28` GCs), enveloped in billowy clouds of **1,123 complete 3D 5-notched-petal sakura blossoms** (iconic cleft/*sakura-kire* petal tips, slender pedicels, dark calyx cups, and radiating golden-yellow stamens) clustered in congested 2–3 flower umbels along wispy perimeter shoots, with **124 sparse emerging finely-serrated young green leaves** peeking subtly at inner twig forks.

![#14 weeping_cherry_blossom](./gallery/4pov/14_weeping_cherry_blossom.webp)

![#14 weeping_cherry_blossom foliage detail](./gallery/detail/14_weeping_cherry_blossom.webp)

![#14 weeping_cherry_blossom botanical references (Prunus x yedoensis)](./gallery/refs/14_weeping_cherry_blossom.webp)

### #15 [`weeping_forsythia`](./archetypes/weeping_forsythia.rp) (`train`) — Hero Weeping Forsythia (*Forsythia suspensa*, 4-Petal Golden Bell Fountain)

Ground-rooted multi-stem arching deciduous fountain shrub (`2.44 × 4.97`) with 24 smooth-GC woody canes erupting directly from a basal root-clump (`y = 0`) in 4 staggered tiers — including 4 tall criss-crossing central crown arches billowing over the dome peak — cascading outward in supple weeping whips (`?P`/`?H`-halted cleanly at `y_min = 0.000` across all 10 seeds `0..9`). Densely clothed in decussate nodal clusters of **3D 4-petal golden-yellow cupped bell flowers** (`#f9a825`, warm orange-amber throat, dark calyx, nodding green pedicels) alongside emerging opposite **simple and trifoliate coarsely-serrated ovate-lanceolate green leaves** (`4,741` sculpted polygons, `194` smooth GCs).

![#15 weeping_forsythia](./gallery/4pov/15_weeping_forsythia.webp)

![#15 weeping_forsythia flower & foliage detail](./gallery/detail/15_weeping_forsythia.webp)

![#15 weeping_forsythia botanical references (Forsythia suspensa)](./gallery/refs/15_weeping_forsythia.webp)

### #16 [`weeping_hanging_ivy`](./archetypes/weeping_hanging_ivy.rp) (`train`) — Hero Hanging English Ivy Trellis (*Hedera helix*, 5-Lobed Palmate Curtain)

Craftsman architectural garden ivy trellis (`2.96 × 4.01`) with plumb corner posts, 45° knee braces, overhanging double-beam header, 2 horizontal mid-rails, and 3 vertical lattice battens rooted cleanly at `y = 0`. Four ground-rooted smooth-GC woody climbing stems ascend the posts and lattice before cresting the top header into billowing ivy cushions and varied-length vertical-draping cascading runners (`?P`-halted cleanly at `y_min = 0.000` across all 10 seeds `0..9`) clothed in **1,988 tropism-immune 14-vertex 5-lobed palmate cordate English ivy leaves** on slender alternating petioles tapering smoothly to delicate juvenile tips.

![#16 weeping_hanging_ivy](./gallery/4pov/16_weeping_hanging_ivy.webp)

![#16 weeping_hanging_ivy foliage detail](./gallery/detail/16_weeping_hanging_ivy.webp)

![#16 weeping_hanging_ivy botanical references (Hedera helix)](./gallery/refs/16_weeping_hanging_ivy.webp)

### #17 [`weeping_willow_canopy`](./archetypes/weeping_willow_canopy.rp) (`train`) — Hero Lakeside Weeping Willow (*Salix babylonica*, 3D Curved `ContourV` Lance Leaves)

Mature lakeside weeping willow (`7.76 × 9.73`) with a sturdy root-flared, gravity-balanced smooth-GC S-curved trunk opening into a broad continuous rounded dome of smooth-GC vaulted scaffold boughs (`MainArch`, `SubVault`, `HighVault`, `ApexVault`), cascading into lush fountain crests and long flexible golden-tan pendulous whips (`?P`-halted cleanly at `y_min = 0.000` across all 10 seeds `0..9`) draped in **~9,350 alternate spiraling 3D gravity-curved `ContourV` linear-lanceolate willow leaves** (~6:1 narrow lance blade, cuneate base, V-midrib shading, long tapering acuminate tip).

![#17 weeping_willow_canopy](./gallery/4pov/17_weeping_willow_canopy.webp)

![#17 weeping_willow_canopy foliage detail](./gallery/detail/17_weeping_willow_canopy.webp)

![#17 weeping_willow_canopy botanical references (Salix babylonica)](./gallery/refs/17_weeping_willow_canopy.webp)

### #18 [`weeping_trailing_jasmine`](./archetypes/weeping_trailing_jasmine.rp) (`val`) — Hero Cascading Jasmine (Seamless 5-Petal Fountain)

Seamless cascading jasmine fountain (`2.55 × 2.12`) with a short smooth-GC woody stem veiled by 3 staggered tiers of softly arching weeping canes (no separate green cap or skirt cut-line). Glossy pointed-ovate green leaves and **tropism-immune, razor-symmetric 5-petal star jasmine blossoms** (`'(3)` cream-yellow petals around `'(7)` golden-amber centers) interweave continuously from the rounded top dome halfway down ~22 varied-length floral waterfalls tapering into green-tipped unopened terminal buds.

![#18 weeping_trailing_jasmine](./gallery/4pov/18_weeping_trailing_jasmine.webp)

![#18 weeping_trailing_jasmine foliage detail](./gallery/detail/18_weeping_trailing_jasmine.webp)

![#18 weeping_trailing_jasmine botanical references (Jasminum / Trachelospermum)](./gallery/refs/18_weeping_trailing_jasmine.webp)

### #19 [`weeping_pergola_wisteria`](./archetypes/weeping_pergola_wisteria.rp) (`test`) — Hero Wisteria Pergola (*Wisteria floribunda*, 3D Papilionaceous Florets & 2D-Staggered Racemes)

Architectural 4-post timber garden pergola (`3.78 × 4.91`) with 45° knee braces, overhanging girders, 6 rafters, and 5 slender transverse roof purlins, anchored by 4 smooth-GC woody wisteria lianas twining up every corner post (`32` GCs). **58 cascading conical purple racemes** are distributed on a quasi-random 2D `(X, Z)` lattice across the rafters, purlins, and overhanging eaves so racemes never line up in rows from `FRONT` or `SIDE +90`. Each raceme blooms base-to-tip with **3D papilionaceous pea-blossom florets** (green pedicels, dark calyces, golden-yellow nectar guides, upturned rounded purple banners, and paired wing/keel petals) tapering into half-open buds and dangling terminal teardrop buds beneath a lush overhead canopy of **9-leaflet odd-pinnate compound Wisteria leaves** (`5,505` sculpted polygons).

![#19 weeping_pergola_wisteria](./gallery/4pov/19_weeping_pergola_wisteria.webp)

![#19 weeping_pergola_wisteria flower & foliage detail](./gallery/detail/19_weeping_pergola_wisteria.webp)

![#19 weeping_pergola_wisteria botanical references (Wisteria floribunda)](./gallery/refs/19_weeping_pergola_wisteria.webp)


---

## 4. Shrubs & Hedges (6)

### #20 [`shrub_box_hedge`](./archetypes/shrub_box_hedge.rp) (`train`) — Hero Formal Clipped Boxwood Hedge (*Buxus sempervirens*)

Crisp formal sheared English boxwood wall (`1.38 × 3.23`) grounded on 5 smooth-GC woody interior stems (`?P`-clipped inside the box volume, `y_min = 0.000`) and densely sheathed across all 5 exposed faces using a blue-noise `R2` low-discrepancy tiling of **~740 opposite-decussate boxwood shoot tips** (`5,192` broadside-shingled 8-vertex rounded-oval leaves, `136,894` modules across 10/10 seeds).

![#20 shrub_box_hedge](./gallery/4pov/20_shrub_box_hedge.webp)

![#20 shrub_box_hedge foliage detail](./gallery/detail/20_shrub_box_hedge.webp)

![#20 shrub_box_hedge botanical references (Buxus sempervirens)](./gallery/refs/20_shrub_box_hedge.webp)

### #21 [`shrub_clipped_dome`](./archetypes/shrub_clipped_dome.rp) (`train`) — Hero Clipped Boxwood Topiary Dome (*Buxus sempervirens*)

Ground-hugging formal sheared boxwood topiary cushion (`1.62 × 2.70`, zero bare lollipop stick, `y_min = 0.000`) built over a 5-stem smooth-GC woody interior stool (`?P`-clipped inside the ellipsoid) blanketed by **690 jittered Fibonacci-spiral opposite-decussate boxwood shoots** (`4,780` broadside-shingled rounded-oval leaves, `124,571` modules across 10/10 seeds) for a seamless velvety sheared surface from every angle.

![#21 shrub_clipped_dome](./gallery/4pov/21_shrub_clipped_dome.webp)

![#21 shrub_clipped_dome foliage detail](./gallery/detail/21_shrub_clipped_dome.webp)

![#21 shrub_clipped_dome botanical references (Buxus sempervirens)](./gallery/refs/21_shrub_clipped_dome.webp)

### #22 [`shrub_woody_bush`](./archetypes/shrub_woody_bush.rp) (`train`) — Hero Common Hazel Woody Bush (*Corylus avellana*)

Wild multi-stem European hazel thicket (`2.72 × 3.78`, `y_min = 0.000`) rising from a broad ground-rooted **14-stem smooth-GC coppice stool + 4 low basal suckers** (`60` GCs) into stochastic billowing broadleaf tiers clothed in distichous twigs of **2,232 sculpted 24-vertex heart-notched cordate, doubly-serrated, abruptly acuminate hazel leaves** (`147,538` modules identically across 10/10 seeds).

![#22 shrub_woody_bush](./gallery/4pov/22_shrub_woody_bush.webp)

![#22 shrub_woody_bush foliage detail](./gallery/detail/22_shrub_woody_bush.webp)

![#22 shrub_woody_bush botanical references (Corylus avellana)](./gallery/refs/22_shrub_woody_bush.webp)

### #23 [`shrub_zigzag_bramble`](./archetypes/shrub_zigzag_bramble.rp) (`train`) — Hero Wild Blackberry Bramble (*Rubus fruticosus*)

Unruly tangled thorny blackberry thicket (`1.85 × 5.51`, `y_min = 0.000`) built from **19 ground-rooted arching zig-zag smooth-GC primocanes and sprawling skirt canes** (`?P`/`?H` floor-guarded cleanly across 10/10 seeds), armed with sleek **recurved cat's-claw hooked prickles**, clothed in **~2,430 16-vertex sharply serrated palmately 5-foliolate & 3-foliolate compound leaves**, and accented with sparse clusters of ripe black and unripe red blackberries (`123.3k–125.2k` modules).

![#23 shrub_zigzag_bramble](./gallery/4pov/23_shrub_zigzag_bramble.webp)

![#23 shrub_zigzag_bramble foliage detail](./gallery/detail/23_shrub_zigzag_bramble.webp)

![#23 shrub_zigzag_bramble botanical references (Rubus fruticosus)](./gallery/refs/23_shrub_zigzag_bramble.webp)

### #24 [`shrub_prostrate_juniper`](./archetypes/shrub_prostrate_juniper.rp) (`val`) — Hero Prostrate Creeping Juniper (*Juniperus horizontalis*)

True convex ground-hugging coastal juniper carpet (`0.60 × 3.06`, `aspect_ratio = 0.196 < 0.45`, `y_min = 0.000`, zero floating saucer stick!) built from **11 asymmetrical gnarled smooth-GC creeping woody leaders** (`$` roll-to-horizontal + `?P` floor guard) and 6 low mounding cushion arms, carpeted in **30.9k finely-forked 3D Cupressaceae scale-cord plumes** speckled with nestled glaucous blue `'(5)` juniper berries (`367` GCs, `144,488` modules across 10/10 seeds).

![#24 shrub_prostrate_juniper](./gallery/4pov/24_shrub_prostrate_juniper.webp)

![#24 shrub_prostrate_juniper foliage detail](./gallery/detail/24_shrub_prostrate_juniper.webp)

![#24 shrub_prostrate_juniper botanical references (Juniperus horizontalis)](./gallery/refs/24_shrub_prostrate_juniper.webp)

### #25 [`shrub_flowering_azalea`](./archetypes/shrub_flowering_azalea.rp) (`test`) — Hero Evergreen Flowering Azalea (*Rhododendron indicum*)

Continuous ground-hugging tiered garden azalea cushion (`1.47 × 2.31`, `y_min = 0.000`, zero bare lollipop gap!) built from **14 smooth-GC multi-tier woody stems + 6 low spreading skirt sprigs** with collision-free spacing. Every twig opens into a clean flat 6-leaf evergreen collar below elevated diverging pedicels carrying crisp **open 3D 5-lobed crimson funnel blossoms** (staggered imbricate lobes, 5-sepal green calyces, flaring funnel throats, and 5 curved golden-anthered stamens — zero leaf-through-petal or flower-through-flower clipping, `123.0k–131.2k` modules across 10/10 seeds).

![#25 shrub_flowering_azalea](./gallery/4pov/25_shrub_flowering_azalea.webp)

![#25 shrub_flowering_azalea flower & foliage detail](./gallery/detail/25_shrub_flowering_azalea.webp)

![#25 shrub_flowering_azalea botanical references (Rhododendron indicum)](./gallery/refs/25_shrub_flowering_azalea.webp)


---

## 5. Palms & Rosettes (6)

### #26 [`palm_agave_rosette`](./archetypes/palm_agave_rosette.rp) (`train`) — Hero Century Plant Rosette (*Agave americana*)

Architectural stemless golden-spiral (`137.508°`) succulent vase rosette (`2.71 × 7.31`, `y_min = 0.000`, preserves `round(leaf_n)` discrete param) of **44 broad, fleshy, concave-upward gutter-cupped spatulate-lanceolate blades** surrounding a tight central folded agave heart spike, armed with **100% flush-embedded recurved dark-brown marginal claw-teeth** along both raised cup rims and stout dark conical terminal dagger spines (`15,167` modules, `619` GCs across 10/10 seeds).

![#26 palm_agave_rosette](./gallery/4pov/26_palm_agave_rosette.webp)

![#26 palm_agave_rosette foliage detail](./gallery/detail/26_palm_agave_rosette.webp)

![#26 palm_agave_rosette botanical references (Agave americana)](./gallery/refs/26_palm_agave_rosette.webp)

### #27 [`palm_curved_coconut`](./archetypes/palm_curved_coconut.rp) (`train`) — Hero Curved Coastal Coconut Palm (*Cocos nucifera*)

Graceful beach-postcard coastal coconut palm (`20.80 × 13.81`, `y_min = 0.000`) rising from a swollen flared root bole up a continuous **smooth-GC ringed S-curved trunk** to a lush 3-tier tropical crown of **24 full-length arching pinnate fronds** packed with **34 drooping feathery `ContourV` ribbon leaflet pairs per frond (`1,410` GCs)**, an emerging upright central spear, and **3 abundant hanging fruiting clusters of 15 ripe brown and fresh green coconuts** (`31,723` modules across 10/10 seeds).

![#27 palm_curved_coconut](./gallery/4pov/27_palm_curved_coconut.webp)

![#27 palm_curved_coconut foliage detail](./gallery/detail/27_palm_curved_coconut.webp)

![#27 palm_curved_coconut botanical references (Cocos nucifera)](./gallery/refs/27_palm_curved_coconut.webp)

### #28 [`palm_cycad_crown`](./archetypes/palm_cycad_crown.rp) (`train`) — Hero Sago Palm Cycad Crown (*Cycas revoluta*)

Prehistoric stout barreled smooth-GC caudex (`6.15 × 11.07`, `y_min = 0.000`) tightly shingled in **84 golden-spiral persistent diamond leaf-base armor scales**, crowned by a dense symmetrical two-flush shuttlecock of **30 stiff arching pinnate fronds** (`32` closely-packed V-lifted rigid needle pinna pairs per frond, `1,766` GCs) framing an intricately scaled central golden-orange **strobilus seed cone** tiled in `64` Fibonacci microsporophyll scales (`33,897` modules across 10/10 seeds).

![#28 palm_cycad_crown](./gallery/4pov/28_palm_cycad_crown.webp)

![#28 palm_cycad_crown foliage detail](./gallery/detail/28_palm_cycad_crown.webp)

![#28 palm_cycad_crown botanical references (Cycas revoluta)](./gallery/refs/28_palm_cycad_crown.webp)

### #29 [`palm_fan_palmetto`](./archetypes/palm_fan_palmetto.rp) (`train`) — Hero Cabbage Fan Palm (*Sabal palmetto*)

Stout gently-swaying smooth-GC coastal fan palm (`15.36 × 10.84`, `y_min = 0.000`) with a flared root base and iconic **woven crisscross split-V persistent petiole "boot" armor** clothing the upper trunk beneath a full, wind-ruffled globular crown of **24 costapalmate fan fronds** (`106°` drooping skirt to `14°` upright center — zero bald hole in `TOP`!), each carrying `23` deeply V-pleated `ContourV` sword rays with gracefully breaking tips radiating from a curved central costa (`13,430` modules, `641` GCs across 10/10 seeds).

![#29 palm_fan_palmetto](./gallery/4pov/29_palm_fan_palmetto.webp)

![#29 palm_fan_palmetto foliage detail](./gallery/detail/29_palm_fan_palmetto.webp)

![#29 palm_fan_palmetto botanical references (Sabal palmetto)](./gallery/refs/29_palm_fan_palmetto.webp)

### #30 [`palm_dragon_tree`](./archetypes/palm_dragon_tree.rp) (`val`) — Hero Socotra Dragon's Blood Tree (*Dracaena cinnabari*)

Iconic wide-umbrella Socotra Island mushroom monolith (`9.09 × 13.13`, `W : H = 1.44 : 1`, `y_min = 0.000`): a stout gnarled root-flared columnar smooth-GC trunk flaring wide and shallow into **3 concentric rings of tightly-woven tangential-splitting dichotomous (`Y → Y → Y`) fleshy sausage boughs** strictly `?P(x, y, z)`-clamped beneath a smooth convex paraboloid dome (zero twigs poking through the top or past the brim), topped by **440 jittered Fibonacci-spiral upward-bristling sword-leaf rosettes** (`5,720` crisp 3D `ContourV` sword leaves, `6,762` GCs) fusing into a plush, continuous circular green mushroom cap (`124,719` modules across 10/10 seeds).

![#30 palm_dragon_tree](./gallery/4pov/30_palm_dragon_tree.webp)

![#30 palm_dragon_tree foliage detail](./gallery/detail/30_palm_dragon_tree.webp)

![#30 palm_dragon_tree botanical references (Dracaena cinnabari)](./gallery/refs/30_palm_dragon_tree.webp)

### #31 [`palm_banana_clump`](./archetypes/palm_banana_clump.rp) (`test`) — Hero Tropical Banana Clump (*Musa acuminata*)

Lush tropical mat of **8 staggered smooth-GC pseudostems** (`9.88 × 11.53`, `y_min = 0.000` — tall mature fruiting trunks, mid followers, and sprouting basal pups) wrapped at the soil line in dried reddish-brown clasping leaf sheaths, topped by upright furled central cigar spears and huge sweeping concave-upward broad tropical green paddle leaves with matching natural green midribs, accented by a showpiece arching inflorescence bearing **7 dense spiral hands of plump upward-curving green-to-golden bananas** above a sculpted deep-purple teardrop banana heart (`bell`) framed by 3 gracefully peeling purple bracts (`9,418` modules, `146` GCs across 10/10 seeds).

![#31 palm_banana_clump](./gallery/4pov/31_palm_banana_clump.webp)

![#31 palm_banana_clump foliage detail](./gallery/detail/31_palm_banana_clump.webp)

![#31 palm_banana_clump botanical references (Musa acuminata)](./gallery/refs/31_palm_banana_clump.webp)


---

## 6. Ferns (6)

### #32 [`fern_arching_sword`](./archetypes/fern_arching_sword.rp) (`train`) — Hero Western Sword Fern (*Polystichum munitum*)

Exuberant upright-arching woodland shuttlecock fountain (`5.13 × 13.15`, `y_min = 0.000`, preserves `round(frond_n)` discrete param) of **34 graceful pinnate sword fronds** emerging from a scaly dark woody rhizome crown ringed with 5 nestled central baby fiddleheads. Every smooth-GC frond tapers from an appressed chestnut-scaly stipe through **~28 closely-ranked overlapping pairs of botanically authentic 18-vertex auriculate ("sword-hilt") finely-serrated pinnae** whose basal thumb lobes point cleanly toward the frond apex (`89,403` modules, `2,032` sculpted polygons, `74` GCs across 10/10 seeds).

![#32 fern_arching_sword](./gallery/4pov/32_fern_arching_sword.webp)

![#32 fern_arching_sword foliage detail](./gallery/detail/32_fern_arching_sword.webp)

![#32 fern_arching_sword botanical references (Polystichum munitum)](./gallery/refs/32_fern_arching_sword.webp)

### #33 [`fern_bipinnate_bracken`](./archetypes/fern_bipinnate_bracken.rp) (`train`) — Hero Common Bracken Fern (*Pteridium aquilinum*)

Layered woodland stand of **7 staggered creeping-rhizome bracken fronds** (`4.42 × 13.13`, `y_min = 0.000`) rising individually on stout upright smooth-GC olive-brown stipes before bending cleanly outward (`66°`) into overlapping broad **deltoid tripartite / bipinnate-tripinnatifid lacy canopies** with true fractal L-system self-similarity: 5 pairs of tapering `PrimaryPinna` tiers along the lower rachis hand off directly into a **terminal `PrimaryPinna` forming the entire upper frond apex**, so the frond tip mirrors the exact lacy scalloped progression (`ScallopedPinnule → TongueLobe → TaperApex`) and crisp triangular point of every lateral pinna (`100,905` modules, `1,365` sculpted polygons, `91` GCs across 10/10 seeds).

![#33 fern_bipinnate_bracken](./gallery/4pov/33_fern_bipinnate_bracken.webp)

![#33 fern_bipinnate_bracken foliage detail](./gallery/detail/33_fern_bipinnate_bracken.webp)

![#33 fern_bipinnate_bracken botanical references (Pteridium aquilinum)](./gallery/refs/33_fern_bipinnate_bracken.webp)

### #34 [`fern_coiled_fiddlehead`](./archetypes/fern_coiled_fiddlehead.rp) (`train`) — Hero Ostrich Fern Spring Fiddleheads (*Matteuccia struthiopteris*)

Sculptural upright spring woodland crown (`5.23 × 7.60`, `y_min = 0.000`, preserves `round(crosier_n)` & `round(uncurl_n)`) rising from a scaly dark caudex mound with **11 stout plump tightly-wound fiddlehead crosiers** (compact nested `2.05`-turn smooth-GC spirals with zero hollow air gap, tucked inner green pinna-buds, and appressed papery chestnut sheath scales) ringed by **10 upright-arching half-unfurled spring fronds** opening accordion-pleated pinnae below coiled scaly crosier tips (`62,939` modules, `2,302` polygons, `32` GCs across 10/10 seeds).

![#34 fern_coiled_fiddlehead](./gallery/4pov/34_fern_coiled_fiddlehead.webp)

![#34 fern_coiled_fiddlehead foliage detail](./gallery/detail/34_fern_coiled_fiddlehead.webp)

![#34 fern_coiled_fiddlehead botanical references (Matteuccia struthiopteris)](./gallery/refs/34_fern_coiled_fiddlehead.webp)

### #35 [`fern_tree_fern`](./archetypes/fern_tree_fern.rp) (`train`) — Hero Soft Tree Fern (*Dicksonia antarctica*)

Prehistoric rainforest tree fern (`11.94 × 14.64`, `y_min = 0.000`, preserves `round(frond_n)`) rising on a thick, tapered, **shaggy fibrous root-matted smooth-GC caudex** clothed in 120 hanging fibrous thatch scales and a weathered drooping dead-frond collar beneath **7 fuzzy rusty-brown coiled crown croziers** nestled at the apex, exploding into a lush 3-tier shuttlecock umbrella of **28 overarching lacy bipinnate fronds** built from 25-vertex deeply comb-lobed pinnae (`88,874` modules, `1,604` polygons, `76` GCs across 10/10 seeds).

![#35 fern_tree_fern](./gallery/4pov/35_fern_tree_fern.webp)

![#35 fern_tree_fern foliage detail](./gallery/detail/35_fern_tree_fern.webp)

![#35 fern_tree_fern botanical references (Dicksonia antarctica)](./gallery/refs/35_fern_tree_fern.webp)

### #36 [`fern_maidenhair`](./archetypes/fern_maidenhair.rp) (`val`) — Hero Northern Maidenhair Fern (*Adiantum pedatum*)

Cascading woodland fountain mound (`4.67 × 12.20`, `y_min = 0.000`, `stochastic: true`, preserves `round(stipe_n)`) of **18 glossy slender dark-ebony wiry smooth-GC stipes** (including 4 inward-arching central crown fronds eliminating any `TOP` donut hole) forking cleanly into twin curved horizontal **horseshoe pedate arms** radiating 7–9 hairline ebony fingers combed densely with **~3,215 scalloped 13-vertex flabellate-oblong maidenhair pinnules** on microscopic dark petiolules (`124.9k–127.9k` modules across 10/10 stochastic seeds).

![#36 fern_maidenhair](./gallery/4pov/36_fern_maidenhair.webp)

![#36 fern_maidenhair foliage detail](./gallery/detail/36_fern_maidenhair.webp)

![#36 fern_maidenhair botanical references (Adiantum pedatum)](./gallery/refs/36_fern_maidenhair.webp)

### #37 [`fern_hartstongue_rosette`](./archetypes/fern_hartstongue_rosette.rp) (`test`) — Hero Hart's-Tongue Fern (*Asplenium scolopendrium*)

Lush multi-tier woodland rosette (`3.97 × 11.79`, `y_min = 0.000`, preserves `round(frond_n)`) of **30 glossy concave-upward strap-leaved fronds** (`/(180) ContourCup`, plus 4 nestled coiled central crosiers) with abrupt cordate heart-eared bases, silky **34-segment sinusoidal ruffled undulating margins**, matching green smooth-GC central rachises over scaly dark basal petioles, and authentic **parallel diagonal russet-brown linear sori bars** placed on a dedicated dorsal underside track with zero bleed-through on the pure emerald upper face (`22,971` modules, `660` sori segments, `95` GCs across 10/10 seeds).

![#37 fern_hartstongue_rosette](./gallery/4pov/37_fern_hartstongue_rosette.webp)

![#37 fern_hartstongue_rosette foliage detail](./gallery/detail/37_fern_hartstongue_rosette.webp)

![#37 fern_hartstongue_rosette botanical references (Asplenium scolopendrium)](./gallery/refs/37_fern_hartstongue_rosette.webp)


---

## 7. Grasses & Reeds (6)

### #38 [`grass_cattail_reed`](./archetypes/grass_cattail_reed.rp) (`train`) — Hero Broadleaf Cattail (*Typha latifolia*)

Dense natural marsh stand of creeping-rhizome shoots sheathing broad flat-to-shallowly-channeled linear `ContourV` sword blades (reaching tall alongside and past the spikes) around 10 stout cylindrical smooth-GC green culms crowned by plump velvety dark-brown rounded female spikes and contiguous tapered golden-tan male apical spires.

![#38 grass_cattail_reed](./gallery/4pov/38_grass_cattail_reed.webp)

![#38 grass_cattail_reed foliage detail](./gallery/detail/38_grass_cattail_reed.webp)

![#38 grass_cattail_reed botanical references (Typha latifolia)](./gallery/refs/38_grass_cattail_reed.webp)

### #39 [`grass_drooping_wheat`](./archetypes/grass_drooping_wheat.rp) (`train`) — Hero Common Bread Wheat (*Triticum aestivum*)

Lush golden harvest clump of 22 jointed hollow smooth-GC straw culms emerging from clasping golden stubble blades with swollen darker-amber culm nodes and arching flag leaves, bowing gracefully into heavy ripe swan-neck arcs under plump 4-ranked tightly shingled wheat ears bristling with sunlit golden awns.

![#39 grass_drooping_wheat](./gallery/4pov/39_grass_drooping_wheat.webp)

![#39 grass_drooping_wheat foliage detail](./gallery/detail/39_grass_drooping_wheat.webp)

![#39 grass_drooping_wheat botanical references (Triticum aestivum)](./gallery/refs/39_grass_drooping_wheat.webp)

### #40 [`grass_ornamental_tuft`](./archetypes/grass_ornamental_tuft.rp) (`train`) — Hero Chinese Silver Grass (*Miscanthus sinensis*)

Opulent overflowing cascading emerald fountain mound of 136 stochastic `?P`-clamped V-keeled ribbon blades over golden basal thatch, pierced by 13 tall slender flowering culms exploding into silky, feathery, fan-shaped branching golden-buff panicle plumes.

![#40 grass_ornamental_tuft](./gallery/4pov/40_grass_ornamental_tuft.webp)

![#40 grass_ornamental_tuft foliage detail](./gallery/detail/40_grass_ornamental_tuft.webp)

![#40 grass_ornamental_tuft botanical references (Miscanthus sinensis)](./gallery/refs/40_grass_ornamental_tuft.webp)

### #41 [`grass_whorled_bamboo`](./archetypes/grass_whorled_bamboo.rp) (`train`) — Hero Timber / Moso Bamboo (*Phyllostachys edulis*)

Serene architectural grove of 7 balanced outward-leaning hollow green smooth-GC culms with refined double-ridged pale sheath-scar nodal rings, bare stately lower canes, alternating unequal paired *Phyllostachys* upper nodal branches, and airy drooping clouds of 2,286 slender 7:1 lanceolate bamboo leaves.

![#41 grass_whorled_bamboo](./gallery/4pov/41_grass_whorled_bamboo.webp)

![#41 grass_whorled_bamboo foliage detail](./gallery/detail/41_grass_whorled_bamboo.webp)

![#41 grass_whorled_bamboo botanical references (Phyllostachys edulis)](./gallery/refs/41_grass_whorled_bamboo.webp)

### #42 [`grass_tussock_sedge`](./archetypes/grass_tussock_sedge.rp) (`val`) — Hero Tussock Sedge (*Carex stricta* / *C. elata*)

Elevated shaggy fibrous peat-and-sheath tussock hummock draped in overlapping dried chestnut and straw basal skirts and erupting into an opulent stochastic cascading mop of 190 `?P`-clamped V-keeled sedge blades, pierced by 14 gracefully arching triangular culms bearing dark-brown shingled cylindrical staminate and pistillate spikes subtended by slender leafy bracts.

![#42 grass_tussock_sedge](./gallery/4pov/42_grass_tussock_sedge.webp)

![#42 grass_tussock_sedge foliage detail](./gallery/detail/42_grass_tussock_sedge.webp)

![#42 grass_tussock_sedge botanical references (Carex stricta / C. elata)](./gallery/refs/42_grass_tussock_sedge.webp)

### #43 [`grass_papyrus_umbel`](./archetypes/grass_papyrus_umbel.rp) (`test`) — Hero Egyptian Papyrus (*Cyperus papyrus*)

Lush marsh stand of 13 tall staggered smooth triangular green stalks (`ContourSides(3)`) rising symmetrically from tight clasping papery brown basal sheathing scales, each crowned by a compact chestnut-brown papery involucre cup erupting into an opulent full-sphere fireworks pom-pom umbel of 88 hair-fine arching emerald bract rays frosted with sunlit golden-tan spikelet clusters.

![#43 grass_papyrus_umbel](./gallery/4pov/43_grass_papyrus_umbel.webp)

![#43 grass_papyrus_umbel foliage detail](./gallery/detail/43_grass_papyrus_umbel.webp)

![#43 grass_papyrus_umbel botanical references (Cyperus papyrus)](./gallery/refs/43_grass_papyrus_umbel.webp)


---

## 8. Flowers & Inflorescences (6)

### #44 [`flower_bell_raceme`](./archetypes/flower_bell_raceme.rp) (`train`) — Hero Bellflower (*Campanula rapunculoides / C. medium*)

Lush cottage-garden clump of 3 graceful ascending raceme spires rising out of an overlapping basal rosette of 14 serrated cordate-ovate leaves, with smooth curved swan-neck pedicels suspending truly hollow 5-lobed violet bell corollas (with reflexed green star calyxes and visible golden 3-cleft styles & 5 stamens) progressing cleanly to nodding calyx-clasped apical buds.

![#44 flower_bell_raceme](./gallery/4pov/44_flower_bell_raceme.webp)

![#44 flower_bell_raceme foliage detail](./gallery/detail/44_flower_bell_raceme.webp)

![#44 flower_bell_raceme botanical references (Campanula)](./gallery/refs/44_flower_bell_raceme.webp)

### #45 [`flower_daisy_capitulum`](./archetypes/flower_daisy_capitulum.rp) (`train`) — Hero Black-Eyed Susan (*Rudbeckia hirta*)

Multi-stemmed golden garden clump of 7 gracefully arching leafy stems and 2 emerging green-bracted buds rising from a basal rosette of 14 coarsely serrated lance-ovate leaves, each capitulum bearing a velvety chocolate-ebony oblate-spheroid button dome packed seamlessly shoulder-to-shoulder with 144 Fibonacci spiral micro-florets (woven espresso/ebony crown over a delicate golden-pollen lower collar), double reflexed green involucres, and 18 radiating golden-yellow ray petals emerging tightly beneath the button rim.

![#45 flower_daisy_capitulum](./gallery/4pov/45_flower_daisy_capitulum.webp)

![#45 flower_daisy_capitulum foliage detail](./gallery/detail/45_flower_daisy_capitulum.webp)

![#45 flower_daisy_capitulum botanical references (Rudbeckia hirta)](./gallery/refs/45_flower_daisy_capitulum.webp)

### #46 [`flower_orchid_stem`](./archetypes/flower_orchid_stem.rp) (`train`) — Hero Moth Orchid (*Phalaenopsis*)

Distichous basal rosette of 5 broad, thick, waxy rounded-tip oblong-obovate strap leaves and 7 sinuous green-tipped fleshy aerial roots anchoring a graceful forward-facing swan-neck flower spike (with short side-branch) bearing silky 8-segment 3D zygomorphic Moth Orchid blooms (broad overlapping rounded moth-wing petals, 3 sepals, sculpted 3-lobed crimson-gold labellum with curling whisker cirrhi) and plump oval buds.

![#46 flower_orchid_stem](./gallery/4pov/46_flower_orchid_stem.webp)

![#46 flower_orchid_stem foliage detail](./gallery/detail/46_flower_orchid_stem.webp)

![#46 flower_orchid_stem botanical references (Phalaenopsis)](./gallery/refs/46_flower_orchid_stem.webp)

### #47 [`flower_tulip_cluster`](./archetypes/flower_tulip_cluster.rp) (`train`) — Hero Garden Tulip (*Tulipa gesneriana*)

Spring garden clump of 7 cleanly spaced, gently swaying smooth-GC stems and 2 perimeter buds embraced by outward-sweeping undulating clasping tulip leaves and crowned by silky 9-segment strictly concentric non-intersecting two-whorl scarlet goblets (zero petal or head clipping) revealing dark ebony eyes, golden halo rings, 3-lobed golden stigmas, and 6 dark-anthered stamens inside every open cup.

![#47 flower_tulip_cluster](./gallery/4pov/47_flower_tulip_cluster.webp)

![#47 flower_tulip_cluster foliage detail](./gallery/detail/47_flower_tulip_cluster.webp)

![#47 flower_tulip_cluster botanical references (Tulipa gesneriana)](./gallery/refs/47_flower_tulip_cluster.webp)

### #48 [`flower_lupine_spike`](./archetypes/flower_lupine_spike.rp) (`val`) — Hero Large-Leaved Lupine (*Lupinus polyphyllus*)

Cottage-garden clump featuring a grounded overflowing basal mound of 16 long-petioled palmate compound leaves (9 radiating oblanceolate leaflets per umbrella wheel) and 5 well-spaced narrowly conical bicolored violet-banner and cobalt-keel flower spires tapering cleanly across 18 dense verticillate whorls into sharp green-calyxed bud pinnacles.

![#48 flower_lupine_spike](./gallery/4pov/48_flower_lupine_spike.webp)

![#48 flower_lupine_spike foliage detail](./gallery/detail/48_flower_lupine_spike.webp)

![#48 flower_lupine_spike botanical references (Lupinus polyphyllus)](./gallery/refs/48_flower_lupine_spike.webp)

### #49 [`flower_compound_umbel`](./archetypes/flower_compound_umbel.rp) (`test`) — Hero Golden Fennel / Dill (*Foeniculum vulgare / Anethum graveolens*)

Stately branching hollow green herbaceous stem with clasping fluted nodal leaf sheaths, ultra-lacy feathery tripinnate filiform foliage, and 5 tiered architectural golden-yellow flat-topped compound umbels (18 curving primary ribs per umbel supporting crisp secondary umbellets of 5-petal golden star florets with warm amber centers).

![#49 flower_compound_umbel](./gallery/4pov/49_flower_compound_umbel.webp)

![#49 flower_compound_umbel foliage detail](./gallery/detail/49_flower_compound_umbel.webp)

![#49 flower_compound_umbel botanical references (Foeniculum / Anethum)](./gallery/refs/49_flower_compound_umbel.webp)


---

## 9. Fruiting Shrubs, Vines & Herbs (6)

### #50 [`fruit_berry_bush`](./archetypes/fruit_berry_bush.rp) (`train`) — Hero Gooseberry Bush (*Ribes uva-crispa*)

Dense, mounded-sprawling 18-cane gooseberry shrub rising cleanly from ground level (`y_min = 0.000` across 10/10 stochastic seeds) with smooth-GC arching woody canes armed with paired nodal prickle spines, airy 5-lobed rounded-toothed palmate gooseberry leaves, and abundant plump true-diameter `2*R` burgundy-red gooseberries hanging beneath the canes tipped with dried brown calyx tufts.

![#50 fruit_berry_bush](./gallery/4pov/50_fruit_berry_bush.webp)

![#50 fruit_berry_bush foliage detail](./gallery/detail/50_fruit_berry_bush.webp)

![#50 fruit_berry_bush botanical references (Ribes uva-crispa)](./gallery/refs/50_fruit_berry_bush.webp)

### #51 [`fruit_legume_vine`](./archetypes/fruit_legume_vine.rp) (`train`) — Hero Climbing Pea / Legume Vine (*Pisum sativum*)

Three organically staggered climbing pea vines spiraling snugly around a centered rustic tapered wooden garden bean pole (with subtle bamboo internode rings poking naturally above the top shoot, `y_min = 0.000`). Each node radiates cleanly outward with broad ear-like clasping stipules, open-fanned pinnate compound leaves terminating in 3-pronged curling corkscrew tendrils, silky smoothly-contoured 5-seed-beaded flattened green pea pods hanging straight downward under gravity beneath 5-pointed star calyxes, and delicate heirloom two-tone violet-crimson papilionaceous pea blossoms near the upper shoots.

![#51 fruit_legume_vine](./gallery/4pov/51_fruit_legume_vine.webp)

![#51 fruit_legume_vine foliage detail](./gallery/detail/51_fruit_legume_vine.webp)

![#51 fruit_legume_vine botanical references (Pisum sativum)](./gallery/refs/51_fruit_legume_vine.webp)

### #52 [`fruit_strawberry_runner`](./archetypes/fruit_strawberry_runner.rp) (`train`) — Hero Strawberry Runner (*Fragaria × ananassa / F. vesca*)

Organic, naturally irregular clonal strawberry clump (`y_min = 0.000`) with varied-age spiral-phyllotaxis trifoliate foliage (large sprawling outer leaves on curving twisted petioles, shingled mid leaves, and tight upright young heart leaves masking the crown hub), perimeter fruiting scapes draping plump broad-shouldered heart-conical crimson strawberries studded with 3 flush rings of golden achenes and 7-pointed green star calyx caps, dainty 5-petal blossoms, and 3 asymmetrically angled, varied-length exact symmetric-arch stolon runners rooting flush at `y = 0.000` into organically distinct daughter plantlets (established fruiting daughter + trailing runner tip, mid daughter, and young 4-leaf baby plantlet).

![#52 fruit_strawberry_runner](./gallery/4pov/52_fruit_strawberry_runner.webp)

![#52 fruit_strawberry_runner foliage detail](./gallery/detail/52_fruit_strawberry_runner.webp)

![#52 fruit_strawberry_runner botanical references (Fragaria)](./gallery/refs/52_fruit_strawberry_runner.webp)

### #53 [`fruit_tomato_shoot`](./archetypes/fruit_tomato_shoot.rp) (`train`) — Hero Vine / Cherry Tomato Shoot (*Solanum lycopersicum*)

Sturdy sympodially-branching garden cherry tomato plant (`y_min = 0.000`) with irregularly pinnate coarsely-lobed compound leaves (including tiny intercalary leaflets), 8 drooping multi-fruit trusses carrying plump oblate `2*R` tomatoes with natural proximal-to-distal ripening progression (crimson → sunset-orange → baby green) beneath 5-pointed star green calyxes, and dainty upper cymes of strongly-reflexed golden star *Solanum* flowers exposing prominent conical orange anther cones.

![#53 fruit_tomato_shoot](./gallery/4pov/53_fruit_tomato_shoot.webp)

![#53 fruit_tomato_shoot foliage detail](./gallery/detail/53_fruit_tomato_shoot.webp)

![#53 fruit_tomato_shoot botanical references (Solanum lycopersicum)](./gallery/refs/53_fruit_tomato_shoot.webp)

### #54 [`fruit_currant_herb`](./archetypes/fruit_currant_herb.rp) (`val`) — Hero Red Currant Bush (*Ribes rubrum*)

Full rounded 11-cane arching woody red currant shrub (`y_min = 0.000`) clothed in crisp 5-lobed maple-like coarsely serrated cordate leaves framing tightly-strung jewel-like vertical crimson strigs of 8–12 graduated spherical `2*R` red currant berries, each tipped at its bottom pole with a tiny dark calyx eye.

![#54 fruit_currant_herb](./gallery/4pov/54_fruit_currant_herb.webp)

![#54 fruit_currant_herb foliage detail](./gallery/detail/54_fruit_currant_herb.webp)

![#54 fruit_currant_herb botanical references (Ribes rubrum)](./gallery/refs/54_fruit_currant_herb.webp)

### #55 [`fruit_trailing_gourd`](./archetypes/fruit_trailing_gourd.rp) (`test`) — Hero Trailing Pumpkin / Gourd Vine (*Cucurbita pepo*)

Sprawling ground-hugging pumpkin patch (`y_min = 0.000`) built from 4 meandering horizontal vines and lateral runners sending up massive broad 5-lobed deeply-cordate scalloped shield leaves, coiling helical tendrils, big bright golden 5-lobed flaring trumpet squash blossoms, and 5 plump deeply 10-ribbed oblate orange pumpkins sitting flat on `y = 0.000` with indented stem basins and thick curved 5-angled fluted woody handles.

![#55 fruit_trailing_gourd](./gallery/4pov/55_fruit_trailing_gourd.webp)

![#55 fruit_trailing_gourd foliage detail](./gallery/detail/55_fruit_trailing_gourd.webp)

![#55 fruit_trailing_gourd botanical references (Cucurbita pepo)](./gallery/refs/55_fruit_trailing_gourd.webp)


---

## 10. Root Systems (6)

### #56 [`root_branching_rhizome`](./archetypes/root_branching_rhizome.rp) (`train`) — Hero Creeping Nodular Rhizome (*Iris germanica* / *Polygonatum*)

Asymmetric horizontal creeping rhizome network (`3.16 × 6.10`, `y_min = -1.682`, `?P`/`?H` depth-band constrained just beneath `y = 0`) built from plump dorsoventrally-flattened smooth-GC nodular internodes ringed with dark annular leaf-scar collars, densely bearded underneath with sinuous branching adventitious cord roots, and sending crisp flat equitant bearded-iris sword-leaf fans and young pointed shoot spears proudly upright through the `y = 0` soil plane (`115.8k` modules, `16.6k` root segments, `253` GCs across 10/10 seeds).

![#56 root_branching_rhizome](./gallery/4pov/56_root_branching_rhizome.webp)

![#56 root_branching_rhizome organ detail](./gallery/detail/56_root_branching_rhizome.webp)

![#56 root_branching_rhizome botanical references (Iris / Polygonatum)](./gallery/refs/56_root_branching_rhizome.webp)

### #57 [`root_buttress_surface`](./archetypes/root_buttress_surface.rp) (`train`) — Hero Tropical Plank-Buttress Trunk (*Ceiba pentandra* / *Ficus*)

Sculpted rainforest lower bole (`6.58 × 9.46`, `y_min = -2.579`) rising into muscular forked upper scaffold boughs and flaring seamlessly through **7 staggered, asymmetric, strictly concave vertical `ScaleContour` plank-buttress walls** plus 3 tucked inter-buttress ribs (zero detached shoulder spikes or radial symmetry), grounded by a **biomechanically authentic Crook–Ennos–Banks (1997) subterranean system**: a gnarled oblique inner root-plate bowl & central tap-pivot beneath the trunk, **bold smooth-GC woody sinker stakes anchored specifically beneath each buttress foot at organically staggered depths** (`?P`-bounded by `-max_depth`), and genuinely shallow, sideways-branching snaking topsoil surface roots with zero dangling comb-curtain (`30.6k` modules, `3,538` segments, `475` GCs across 10/10 seeds).

![#57 root_buttress_surface](./gallery/4pov/57_root_buttress_surface.webp)

![#57 root_buttress_surface organ detail](./gallery/detail/57_root_buttress_surface.webp)

![#57 root_buttress_surface botanical references (Ceiba / Ficus)](./gallery/refs/57_root_buttress_surface.webp)

### #58 [`root_deep_taproot`](./archetypes/root_deep_taproot.rp) (`train`) — Hero Deep Subterranean Taproot (*Taraxacum* / *Asteraceae*)

Continuous sinuous lenticel-ringed smooth-GC storage taproot (`5.34 × 5.35`, `y_min = -4.897`, `?P`/`?H` subterranean) plunging deep below `y = 0` with an authentic subordinate deep sinker fork, depth-stratified crooked multi-order lateral feeder roots transitioning smoothly from wide topsoil exploration (`lat_spread`) to steep moisture-seeking deep tendrils, and a compact low above-ground basal rosette of 10 backward-toothed runcinate dandelion leaves (`63.5k` modules, `9,690` root segments, `10` polygons, `28` GCs across 10/10 seeds).

![#58 root_deep_taproot](./gallery/4pov/58_root_deep_taproot.webp)

![#58 root_deep_taproot organ detail](./gallery/detail/58_root_deep_taproot.webp)

![#58 root_deep_taproot botanical references (Excavated Photo + Botanical Plate)](./gallery/refs/58_root_deep_taproot.webp)

### #59 [`root_fibrous_mat`](./archetypes/root_fibrous_mat.rp) (`train`) — Hero Monocot Fibrous Root Mat (*Poaceae*)

Dense shallow stochastic subterranean fibrous root cloud (`2.37–2.64 × 3.40–3.82`, `y_min = -1.75` to `-2.02`, strictly `?P`/`?H` subterranean with NO central taproot and zero pinwheel symmetry) launched from 30 slender equal-caliber adventitious crown roots across 3 spread tiers with 4-way `weight` soil-dodging branching, crowned right on `y = 0` by a crisp compact arching 20-blade *Poaceae* grass tussock (`29.3k–33.8k` modules, `3,880–4,534` fine root segments, `18` GCs across 10/10 stochastic seeds).

![#59 root_fibrous_mat](./gallery/4pov/59_root_fibrous_mat.webp)

![#59 root_fibrous_mat organ detail](./gallery/detail/59_root_fibrous_mat.webp)

![#59 root_fibrous_mat botanical references (Washed Photo + Botanical Plate)](./gallery/refs/59_root_fibrous_mat.webp)

### #60 [`root_tuberous_stock`](./archetypes/root_tuberous_stock.rp) (`val`) — Hero Clustered Tuberous Rootstock (*Dahlia pinnata*)

Organic gardener's *Dahlia* rootstock clump (`2.85 × 4.90`, `y_min = -2.132`) with sturdy multi-stem woody basal stalks and sprouting serrated trifoliate *Dahlia* basal shoots above `y = 0`, descending into a knobby crown caudex radiating **13 distinct, individually sculpted plump bulbous and curved spindle earthy-brown storage tubers** on slender dark-collared necks across 2 tumbling asymmetric tiers, trailing rich `?P`-bounded crooked absorptive rootlets (`17.1k` modules, `2,474` root segments, `24` leaflets, `24` GCs across 10/10 seeds).

![#60 root_tuberous_stock](./gallery/4pov/60_root_tuberous_stock.webp)

![#60 root_tuberous_stock organ detail](./gallery/detail/60_root_tuberous_stock.webp)

![#60 root_tuberous_stock botanical references (Dahlia pinnata)](./gallery/refs/60_root_tuberous_stock.webp)

### #61 [`root_aerial_prop`](./archetypes/root_aerial_prop.rp) (`test`) — Hero Red Mangrove Aerial Prop Roots (*Rhizophora mangle*)

Coastal red mangrove (`7.27 × 5.64`, `y_min = -1.728`, deterministic `test` benchmark fixture preserving order-0 elevated trunk and `?P` `y <= 0` waterline trigger) elevated on **3 staggered tiers of wide-leaping, wildly asymmetric interlacing arched stilt prop roots** plus a flying lower-canopy dropper root (zero 5-spoke star!), bursting cleanly upon crossing `y <= 0` into dense submerged tidal feeder roots (`feeder_depth` sensitive down to `-2.30+`), and crowned by a lush rounded coastal dome of opposite decussate glossy `ContourCup` elliptical mangrove leaves with dangling green-brown cigar propagules (`83.5k` modules, `8,730` segments, `1,314` GCs across 10/10 seeds).

![#61 root_aerial_prop](./gallery/4pov/61_root_aerial_prop.webp)

![#61 root_aerial_prop organ detail](./gallery/detail/61_root_aerial_prop.webp)

![#61 root_aerial_prop botanical references (Rhizophora mangle)](./gallery/refs/61_root_aerial_prop.webp)


---

## 11. Bonsai & Desert Trees (6)

### #62 [`bonsai_cascade_cliff`](./archetypes/bonsai_cascade_cliff.rp) (`train`) — Hero Kengai Cliff-Cascade Bonsai (*Juniperus / Pinus*)

Exhibition-grade Japanese *Kengai* cliff-cascade bonsai gripping the cliff rim at `y = 0` with 6 sinuous muscular smooth-GC *nebari* roots, crowned at the crest by a broad multi-tiered horizontal bonsai apex dome and wind-bleached deadwood *jin* snag, plunging diagonally below `y = 0` (`?P y <= -max_drop`) in dramatic S-curves draped with lush `?H`-leveled horizontal 3D conifer needle cloud pads (`18.6k` needles).

![#62 bonsai_cascade_cliff](./gallery/4pov/62_bonsai_cascade_cliff.webp)

![#62 bonsai_cascade_cliff foliage detail](./gallery/detail/62_bonsai_cascade_cliff.webp)

![#62 bonsai_cascade_cliff botanical references (Kengai Bonsai)](./gallery/refs/62_bonsai_cascade_cliff.webp)

### #63 [`bonsai_windswept_pine`](./archetypes/bonsai_windswept_pine.rp) (`train`) — Hero Fukinagashi Windswept Bonsai Pine (*Pinus thunbergii*)

Dramatic Japanese *Fukinagashi* windswept black pine bonsai anchored flush on `y = 0.000` by 7 flowing sinuous wind-braced *nebari* roots. A muscular S-curving smooth-GC trunk surges leeward with two gnarled windward deadwood *jin* snags, streaming `?H`-leveled horizontal 3D-fanned leeward boughs carpeted in dense manicured 3D Japanese black pine needle cloud pads (`7.9k` needles, asymmetric depth from all 4 views).

![#63 bonsai_windswept_pine](./gallery/4pov/63_bonsai_windswept_pine.webp)

![#63 bonsai_windswept_pine foliage detail](./gallery/detail/63_bonsai_windswept_pine.webp)

![#63 bonsai_windswept_pine botanical references (Fukinagashi Pine Bonsai)](./gallery/refs/63_bonsai_windswept_pine.webp)

### #64 [`desert_opuntia_pads`](./archetypes/desert_opuntia_pads.rp) (`train`) — Hero Prickly Pear Cactus (*Opuntia ficus-indica*)

Lush full-3D multi-stemmed stochastic prickly pear clump (`y_min = 0.000` across 10/10 stochastic seeds) anchored by a gnarled corky basal stem, branching into broad-shouldered rounded-dome obovate flattened paddle cladodes studded with staggered diagonal quincunx rows of flush glochid areoles and fine golden radiating spine tufts, crowned along the upper pad rims with glowing crimson & sunset-orange tuna fruits and radiant two-whorl golden cup-shaped cactus flowers.

![#64 desert_opuntia_pads](./gallery/4pov/64_desert_opuntia_pads.webp)

![#64 desert_opuntia_pads foliage detail](./gallery/detail/64_desert_opuntia_pads.webp)

![#64 desert_opuntia_pads botanical references (Opuntia ficus-indica)](./gallery/refs/64_desert_opuntia_pads.webp)

### #65 [`desert_saguaro_cactus`](./archetypes/desert_saguaro_cactus.rp) (`train`) — Hero Sonoran Saguaro Cactus (*Carnegiea gigantea*)

Rebuilt from 4 full-frame Sonoran Desert reference specimens (`y_min = 0.000`, `H=14.66 W=6.17`, 10/10 seeds): a commanding tall **20-ribbed** accordion central monarch column soaring 3.5+ units cleanly above every lateral arm, anchored with organically feathered weathered basal corking and a muscular lower-mid branching shoulder. Seven plump, muscular **14-ribbed** arms sweep continuously upward along smooth natural C-arcs (ZERO rigid L-pipe bends) from tucked dark-calloused sockets staggered across `30%–47%` height, using exact differential-geometry parallel rib fluting (`ds_rib = ds + r·dθ·cos φ`) so every pleat wraps seamlessly around the heavy curved bellies and converges over the hemispherical domes; finished with crisp dark charcoal-gray ridge spine tufts (`6,764` spines) and lush shoulder-hugging crown garlands of plump olive-green scaly buds & waxy golden-cream funnel blossoms.

![#65 desert_saguaro_cactus](./gallery/4pov/65_desert_saguaro_cactus.webp)

![#65 desert_saguaro_cactus foliage detail](./gallery/detail/65_desert_saguaro_cactus.webp)

![#65 desert_saguaro_cactus botanical references (Carnegiea gigantea, 4 specimens)](./gallery/refs/65_desert_saguaro_cactus.webp)

### #66 [`desert_baobab_tree`](./archetypes/desert_baobab_tree.rp) (`val`) — Hero Monumental Madagascar Baobab (*Adansonia grandidieri*)

Monumental 25-meter Madagascar baobab (*Adansonia grandidieri*) preserving our approved seamless forked `ContourSides(14) StartGC ... EndGC` barrel trunk and wildly asymmetric crooked upside-down-root scaffold arms, now upgraded with **authentic 5-leaflet palmate compound *Adansonia* leaves** (`5,100` slender obovate-elliptic leaflets in `1,020` radiating palmate wheels on fine petioles, `y_min = 0.000`, 10/10 seeds).

![#66 desert_baobab_tree](./gallery/4pov/66_desert_baobab_tree.webp)

![#66 desert_baobab_tree foliage detail](./gallery/detail/66_desert_baobab_tree.webp)

![#66 desert_baobab_tree botanical references (Adansonia grandidieri / digitata)](./gallery/refs/66_desert_baobab_tree.webp)

### #67 [`desert_gnarled_olive`](./archetypes/desert_gnarled_olive.rp) (`test`) — Hero Ancient Mediterranean Olive Tree (*Olea europaea*)

Millennium-old Mediterranean olive tree (`y_min = 0.000` across 10/10 stochastic seeds) featuring a deeply fluted helically braided 5-strand ancient twisted trunk flaring into gnarled gripping buttress roots, 5 crooked spreading scaffold boughs forming a broad billowy sunlit umbrella dome (`H=4.67 W=5.15`), opposite decussate slender lanceolate olive leaves (`2,520` leaf polys), and dangling clusters of glossy black & ripening green olives.

![#67 desert_gnarled_olive](./gallery/4pov/67_desert_gnarled_olive.webp)

![#67 desert_gnarled_olive foliage detail](./gallery/detail/67_desert_gnarled_olive.webp)

![#67 desert_gnarled_olive botanical references (Olea europaea)](./gallery/refs/67_desert_gnarled_olive.webp)
