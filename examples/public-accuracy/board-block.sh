# Public accuracy block. Paste only after the original kit bundle is verified on the receiving machine.
# The helper block defines log, box and seal in Bash. Keep all work inside the remaining slot.
export S R ACCURACY_PREP_ONLY
export -f log box seal
if [[ ${ACCURACY_SECONDS-3600} =~ ^[1-9][0-9]*$ ]]; then
box "${ACCURACY_SECONDS-3600}" bash -s <<'PUBLIC_ACCURACY_BLOCK'
set -o pipefail
A="$S/acc"; mkdir "$A" || exit 1
cat > "$S/acc.py" <<'ACC_EOF'
#!/usr/bin/env python3
"""Public accuracy check on a hosted board: 100 public images, the public ResNet-50, TensorRT on the board's GPU.

Public material only. This file holds no code from any private repository: the standard ImageNet preprocessing,
the URLs of 100 public Wikimedia Commons images and the SHA-256 values of public data. It runs under CPython 3.13
(the standalone build the shell block fetches by hash), with numpy and Pillow unpacked, never installed, from the
PyPI wheels pinned by hash below: the same versions that froze the inputs, because Pillow 12.3 resizes three of these
images one level differently from Pillow 13.0. It uploads nothing and logs in to nothing.

    python3 acc.py prep DIR                 fetch, check and preprocess the images into DIR/in.bin, and into
                                            DIR/in-00.bin to in-09.bin, ten images each, for a batch-10 engine
    python3 acc.py report LABEL OUT...      print one line per image from trtexec --exportOutput files, in order
    python3 acc.py repeat DIR               compare five builds of one engine on the first 20 inputs: build 1 is
                                            DIR/b10-fp16.engine with out-fp16-00/01.json, build n is
                                            DIR/b10-fp16-rN.engine with out-rN-00/01.json

Lines it prints are meant to be copied off the screen; `table sha256` lets the copy be checked at home.
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
import zipfile

UA = "public-imagenet-check/1.0 (one-off reproducibility check; 1 request per 2 s)"
THUMB = "https://thumb.wikimedia.org/wikipedia/commons/thumb/"
FROZEN_INPUTS_SHA256 = "130e8ae2e13183fbda38d6145d59285813e155f4e0baf01cffb3e6553c246530"
WHEELS = {  # module: (url, sha256), cp313 manylinux aarch64, always used, whatever the board has
    "PIL": ("https://files.pythonhosted.org/packages/fb/3c/cd0770e96d20bfd990db024bcbd43897ff3e88da1f4782cf90ea231b1d4f/pillow-13.0.0-cp313-cp313-manylinux_2_27_aarch64.manylinux_2_28_aarch64.whl", "19b66ca0a4d25cc0200b381ce824c7ea090db61427315e73cfb05dbf1b35c369"),
    "numpy": ("https://files.pythonhosted.org/packages/57/06/de83b859944409bb9058bc6110581a3d7fc1f54d6df1222744911d7f6b19/numpy-2.5.5-cp313-cp313-manylinux_2_27_aarch64.manylinux_2_28_aarch64.whl", "ae2b8285d0b4eed24739c3ca9ec0fa424a0247489c01e1d5fe2815a599e11d33"),
}
PILLOW_VERSION, NUMPY_VERSION = "13.0.0", "2.5.5"
# name | path under THUMB | bytes | sha256 of the image file | sha256 of its float32 (little-endian) 3x224x224 tensor
DATA = """
001-tabby-cat.jpg|c/c7/Tabby_cat_with_blue_eyes-3336579.jpg/960px-Tabby_cat_with_blue_eyes-3336579.jpg|191206|cf439a8a90cd05d5922818c34129116fa64eb676c0a0a702295e85d5879e55c2|5c0e77ba4c2e625611df8d594b9b319e753ef48dc7bbb1cea7860680588a82c1
002-golden-retriever.jpg|f/fd/Golden_Retriever_Chewing_A_Stick.jpg/960px-Golden_Retriever_Chewing_A_Stick.jpg|228387|2626bb59e091b15313ab7f86c9909e370aa0174f9759741ae1254db036d49f95|f01f1206e1c44ed1f77a5e798346cb4adcddb2bd3f671f91c6b542fbd705a94e
003-german-shepherd-dog.jpg|d/d9/Black-german-shepherd-29944091920.jpg/960px-Black-german-shepherd-29944091920.jpg|166185|8fed834a513a7d558af86594ad60c29781dc99e2a7eb13b6cfd77d0adfa72a1a|59edca7dd91973a19b514f20db6c81f18b266d0e0bbc16f775827ddb77c12edd
004-beagle.jpg|d/de/Fat_Beagle.jpg/960px-Fat_Beagle.jpg|163669|d45f7c7410a6adc0a030678fcf3faf86a52841dcc8877c2329fb3e8ccfdabb25|3c1300a653a85b0c901cba14d0ed5d44b019099be77b73606202d4b9d8a0f1dc
005-pug-dog.jpg|9/95/A_purebred_mature_7_years_old_pug_dog_sitting.jpg/960px-A_purebred_mature_7_years_old_pug_dog_sitting.jpg|187634|d842cb987e4475b15eb293e279955408b3eda932a64fde77ee73f684a8e3aff6|32de8d23b278e62bc50322398abc9c4341fa73dbde5a9844325a0c83e7c21e85
006-red-fox.jpg|3/37/Red_fox_in_yard%2C_Charlton_MA_2025-12-26.jpg/960px-Red_fox_in_yard%2C_Charlton_MA_2025-12-26.jpg|249461|4572d5e2333b2596a8ec60b4feefa4c4e3c91109067e33ddfcec2e2a13b13534|3997dd2afeaec73432dc54a17b07d797139bcf538df1c75730217247605ba2e4
007-broccoli.jpg|a/a4/Broccoli_Green_Flower.jpg/960px-Broccoli_Green_Flower.jpg|386475|a2f0cd4d64f64d55319e1ce4b0b3aae92713d91a886727b5f3ef8392186b6992|b2a19c810bb90a3fab5c0df9cf8a31a74a9c767264a5b136c0ec1b336586eb36
008-brown-bear.jpg|2/27/Animals_in_Kaliningrad_Zoo_-_Ursus_arctos_-_2024-06-13_-_p11.jpg/960px-Animals_in_Kaliningrad_Zoo_-_Ursus_arctos_-_2024-06-13_-_p11.jpg|317846|599d81191701118eaf6d27e3d132664d210e3fd09bf4d15ae7f85b101e691b6a|a97e283acf3fa0c786d0d856e9c33ba46f0f3c4133a98a926776e687629c1749
009-polar-bear.jpg|a/ac/Polar_Bear_Skeleton_at_South_Australian_Museum.jpg/960px-Polar_Bear_Skeleton_at_South_Australian_Museum.jpg|141550|4331d39dbf81bf29ed77aeac634cd55aa8dff8701c749855691817e1c4522899|d88740e34ca7e9c3c93144a45d7dcc70af6088530863fa407e76f268e56ecdad
010-cauliflower.jpg|e/e8/Blumenkohl_farbig_%28Brassica_oleracea%29_1.jpg/960px-Blumenkohl_farbig_%28Brassica_oleracea%29_1.jpg|225513|499276a6bf12892a545cbb70542764d7433a77fa282f7e39383adbdeabaaca79|4b7519ca668f087ef9af4ca9f2d8c8472fc604dc6b159b3b23b596338a798c51
011-tiger.jpg|f/f5/Tijger_%28Panthera_tigris%29.jpg/960px-Tijger_%28Panthera_tigris%29.jpg|365335|80b09e51e663ddfda98de16ea0fa8a00fa9c49bd0ebeded032b3aae94d2db5a5|aba8865c1e2267b06bbf917f5068d092454c82d815f03ad5ef8663115106949d
012-cheetah.jpg|1/1d/Bowl_with_Cheetah_MET_sf1971-147-1s4.jpg/960px-Bowl_with_Cheetah_MET_sf1971-147-1s4.jpg|114726|3e94baea823ce479ee35867db196dc9411f9a37ded6e4f50de6438dd3f5418ba|cad17935d74064320c7138d7d9fe9ff5f84b21184304182bdb4a4e161af1a5e9
013-zebra.jpg|b/b0/Zebra_squared_%28Unsplash%29.jpg/960px-Zebra_squared_%28Unsplash%29.jpg|173870|9479b3022a7322ae8df69d3d42074f27224715b8724161c1cc9ae5ca4468b75d|72d11c0b22f3a572662881418eada6cb947b2f51860bd23767e4ea827c69862e
014-african-elephant.jpg|6/64/African_bush_elephant_%28Loxodonta_africana%29%2C_Masai_Mara.jpg/960px-African_bush_elephant_%28Loxodonta_africana%29%2C_Masai_Mara.jpg|205281|5ec4f910dba5fa976b3ced17aab1b81aec67a729fb47c3b0f5acc8edaf7c61b3|5afe8b098d0ea086c935020fea1d432a05d6f922dc5bd27215d90f13b3f57c8e
015-hippopotamus.jpg|9/96/Standing_Hippopotamus_MET_DP248993.jpg/960px-Standing_Hippopotamus_MET_DP248993.jpg|116650|2e9258103d9bfd6e1d7f911aac6279db243961bb23d5e2eac6ed0aa47f059c2c|f6068e5bcc756026b18cefc9e455abab3c705b325039016cf2ba66240bf702db
016-bison.jpg|b/b7/Bison_grazing.jpg/960px-Bison_grazing.jpg|176177|4eacdc438994b84ef243c64d1ca76695b43410ef9dbc7ecea0a365c22678d50a|385fa5d751cacc2bd5a93a4544c43095a564550375c52c6c3028c1c87a69315b
017-llama.jpg|c/c7/NMNH-EO_067239_SKULL_Llama_Lama_glama_001.jpg/960px-NMNH-EO_067239_SKULL_Llama_Lama_glama_001.jpg|66700|49a8d796a7526af7552ca6c58244baeba115e23b0d63976edd31443af2c653ba|17611f74662dfa42a7b63d3da61ec9792e4d523a74facf96850a8bf9606ade00
018-camel.jpg|2/21/Camel_in_Gobi_Desert_01.jpg/960px-Camel_in_Gobi_Desert_01.jpg|259027|57b1ce7bd07f99e4292f0a65691c2cdcc7f78e0bc573c32c956fc78dc7b5c86c|4e176fe1fc815e7e8c4912c882acbcf84adf32f4c3e1b8a58e76c438f0f4bc05
019-giant-panda.jpg|6/62/HK_Kwun_Tong_Road_outdoor_square_Yue_Man_Square_%E5%A4%A7%E7%86%8A%E8%B2%93_Giant_Panda_CNY_Chinese_New_Year_January_2025_R12S_04.jpg/960px-HK_Kwun_Tong_Road_outdoor_square_Yue_Man_Square_%E5%A4%A7%E7%86%8A%E8%B2%93_Giant_Panda_CNY_Chinese_New_Year_January_2025_R12S_04.jpg|315344|27aa71953e7265ca5b9b0be27721e0898ed04a6b06c45a93e4c3960ef2144f30|abdb5b3c0f5bab9772bf43f134bca4be59a90e60bb01959f69fd4cd712146cd3
020-koala.jpg|d/d8/Koala_bear_in_a_tree.jpg/960px-Koala_bear_in_a_tree.jpg|329656|f79e04e7f752a02a95d2698622f5f9748714b140eb45f2c37263a198f7b14134|d7ad5962c51d5c109f3bcda2b86cbeb8be2bbf5d47c5c333607f0f36ffa3e7fb
021-bell-pepper.jpg|6/69/Peppers_in_water.jpg/960px-Peppers_in_water.jpg|107796|71b9e0c86ddd687bf18a654a36e454a4ca51a5167117f57ce9be15194b123913|3351113e145cf2c8b427096661217671048046683cfb5de81037cf1402086e0e
022-hamster.jpg|9/94/Hamster_in_the_yard.jpg/960px-Hamster_in_the_yard.jpg|195939|ad0ea58d8ac6f18763c299ff2c4fcf1e46b7d15c9419fcc6c0753d5c77adf58b|822df26434f1e5634bb0cd0ae9c5bf6ee9b53dc9856ff4e07f20f779d91663d1
023-hedgehog.jpg|f/fe/Hedgehog_on_grass_in_the_morning.jpg/960px-Hedgehog_on_grass_in_the_morning.jpg|164942|3ee37d332744daa9ef68876018882149d4003832541b5dcabab430f897e700d3|6df914ec9d62e81626ec4b7a5853c5f2e214465c2e67593ccd5019daf689a331
024-mushroom.jpg|b/bb/%E3%82%BF%E3%83%9E%E3%82%B4%E3%82%BF%E3%82%B1_%28in_the_center-bottom%29%2C_a_local_mushroom_served_at_a_pension_at_Yonezawa_ski_resort.jpg/960px-%E3%82%BF%E3%83%9E%E3%82%B4%E3%82%BF%E3%82%B1_%28in_the_center-bottom%29%2C_a_local_mushroom_served_at_a_pension_at_Yonezawa_ski_resort.jpg|162041|5d79f1d9088531e145672119f5988db82490c99d336db353a93aab21b678946e|2a09989eb278fa6d85f5a6a481e268e765cae75baa86f14e7e5b66967334fba1
025-sea-lion.jpg|7/77/Sea_lion_sunbathing.jpg/960px-Sea_lion_sunbathing.jpg|119121|0b0707f4ccdee37ebadd9f815a38a87943d31ed473e156f6ae2a23b91cb78895|fd94f4dd0226627e6f30ea800ac08ca2da98ee3b57f77c6bfd7c0995d5c1edf3
026-goldfish.jpg|3/33/Carassius_auratus_197778318.jpg/960px-Carassius_auratus_197778318.jpg|110372|dfa6a4dd692d871c7b0395de4279ef7a91d15dc7500c142720a70c67999950c5|dbde57167552c9ebd5e3315a74a7ac897d5d44a6bfdf6a983e4509bf20fdca7f
027-great-white-shark.jpg|9/96/Albino_Great_white_shark_pup_South_Africa_3.jpg/960px-Albino_Great_white_shark_pup_South_Africa_3.jpg|131653|ba051cfbfbe89f49473ba1704f3534d401543e4bac6220a86382c4cca322754c|886aae2c7405f23d55da56caf11446096e8ffc6054c19717dd19939aac4997ae
028-stingray.jpg|e/e2/Stingray_Light_Tank.jpg/960px-Stingray_Light_Tank.jpg|315937|9a62d4b738e6e42bffafbff65285bc7d27ab71f38a903ca62d7057d341cfc98c|b1489e273bc05390342950db927e5f7303c4a1a1966948d879eb2a96805b8100
029-jellyfish.jpg|f/f7/Lion%27s_mane_jellyfish_in_Gullmarn_fjord_at_S%C3%A4mstad_8.jpg/960px-Lion%27s_mane_jellyfish_in_Gullmarn_fjord_at_S%C3%A4mstad_8.jpg|88589|7953606a142e1f55efa1d2cdb2109327a07dbda474ddf48feb012183b02060e4|77c872069b992d3360aecb68f47bfe2d681da6a8526e6618b64c758286192a3b
030-starfish.jpg|c/c0/Asterias_rubens_307854603.jpg/960px-Asterias_rubens_307854603.jpg|164711|c9825bfb160808372153c6983194e1afc44eb0ff504585842596d24628791605|4cacf68d0b8038d0c6285b6fd817f8549fb7c6dae7085a3f96d6286749a3dbd5
031-hermit-crab.jpg|6/61/Hermit_crab_or_Paguroidea_from_the_northwestern_coast_of_the_Persian_Gulf_06.jpg/960px-Hermit_crab_or_Paguroidea_from_the_northwestern_coast_of_the_Persian_Gulf_06.jpg|140057|4c33f1f76a5b4a0b9d24ccbeb5c732d0d282b57411f2835590b4621c09007488|874b5145a57f1731ede48ebcd6d1e7876ff4e1904b8775de16626f99c9283f73
032-lobster.jpg|c/cb/Stacks_of_lobster_traps_in_Norra_Grundsund_7.jpg/960px-Stacks_of_lobster_traps_in_Norra_Grundsund_7.jpg|383929|98834a5745037caa90887255ccbeae7a0979d0840b32bb76d129cdae04431d40|0bb41d5f8a0b39f79bd36ac6035ef98559c121b1b4aea92853686ac8870c9c90
033-pretzel.jpg|6/68/Pretzel_bows%F0%9F%A5%A8.jpg/960px-Pretzel_bows%F0%9F%A5%A8.jpg|271348|25635d2c6268b70a6da5267b25159055e6ffc6aa3b7d869643a4a281bd3ed52a|cfc3b60b50b5c7c7683b8f20766d780d631fcbdc83a279778f6a1912f79e3916
034-ladybird-beetle.jpg|c/c1/Ladybug_eating_aphids._%2849485764276%29.jpg/960px-Ladybug_eating_aphids._%2849485764276%29.jpg|156597|1657021cc84ec80c75535cf5c24956dc0aa56f39f0906d8ce8c4159a2cbf35ae|8e914bb908165c55fa148137658aec6870e48fd2bc4382d14f920d7e10a85c10
035-monarch-butterfly.jpg|f/f4/Danaus_plexippus_-_Monarch_Caterpillar.jpg/960px-Danaus_plexippus_-_Monarch_Caterpillar.jpg|114449|9ab2d67a5951d29afd6f282ea6df8ba6fd588e2205e36a5711890044b5a84a9a|bccd3d3de04d75d4ccc69b2644283846b229b44d371789574bf4d95c19317ff3
036-dragonfly.jpg|2/2d/Dragon_2_hover_test_%2824159153709%29.jpg/960px-Dragon_2_hover_test_%2824159153709%29.jpg|86131|c57d546d9c33a24432890c8c3d9340b047b1df1a47ef069313cd8530e52f58fc|d1441b770fe0e3d51589543f9ae6a1449b4f0257c65ae2b88af54ae8f4917268
037-pizza.jpg|2/22/Tomato_onion_pizza.jpg/960px-Tomato_onion_pizza.jpg|100825|8094463203824b4844ec6f8912e722155e1586f0ba309aa1be5947bbe1248fe6|b24ab6ca28e34804908742ebb697c73e5bbd8f2204765aaebfb6e7f713545b8d
038-garden-spider.jpg|e/ed/Argiope_aurantia%2C_2022-08-14%2C_Beechview%2C_01.jpg/960px-Argiope_aurantia%2C_2022-08-14%2C_Beechview%2C_01.jpg|228642|e04a7f83b1266f77d36ebab003c32b611876c7d9ac4a1ea1bf76b914f552d2bc|7772f9254d88fb3f85e2a2a1e94c0998fede5c3862bba0539fbfcfa5ee1741bb
039-scorpion.jpg|e/e8/Scorpion_found_below_stone.jpg/960px-Scorpion_found_below_stone.jpg|262693|ff585e7ceca4c88953a2096443443953caa0a20417f420aca3e8aba4a03d70d8|c84deb2832ba64ec4f488aadeebd93f8577971982f76e0329ed8ef89d2acf301
040-tree-frog.jpg|2/2e/Photographer_Frog.jpg/960px-Photographer_Frog.jpg|75776|134f845154f00395915e1e212e8700197aca8c536c447f5ad925acfd0dabc9d4|38b7551c573c9deba80a07700630925fcdf7a572f416967c32a8a5e8bf02a353
041-daisy.jpg|0/02/Bellis_perennis_209820644.jpg/960px-Bellis_perennis_209820644.jpg|232509|5f2bc3c5ba768f59160a0015e5705daea007655c2931481a72f8eeb8f940495c|d49e764bf3edacfbe6dd744554d7585632a3e8ce5e6ca6b985a6533f868c2295
042-box-turtle.jpg|5/5e/Terrapene_carolina_ssp._carolina_-_Eastern_Box_Turtle_%286-01-23%29_01.jpg/960px-Terrapene_carolina_ssp._carolina_-_Eastern_Box_Turtle_%286-01-23%29_01.jpg|190596|9a77dccc69bb9e01257f9dc613827a5de4901e3b111c6ee1a9f85b58f9aa29b9|1047a9cabe0e43b91a1c5c8e34fc496172f1ed33f9b386482cb75b95f929bc15
043-iguana.jpg|e/e1/Iguana_Iguana_from_Margarita_Island.jpg/960px-Iguana_Iguana_from_Margarita_Island.jpg|145680|a631656c368e21fb996609bd76c1dc0e69ac1b2e3881e9e1a16bc0fab6d71671|a4743e50e05fda6038057a92921c0afa2b9a686c5a54a7edc34c0010e0128610
044-chameleon.jpg|7/77/Chameleon_Yekaterinburg_2026.jpg/960px-Chameleon_Yekaterinburg_2026.jpg|409680|81c4af80663c0c299ae2e9d75e78f43e5ffbbf7899a0879ce64b4bbfba0aeadd|f260935a8d41f0d87e2110b96a1397bf54078c0bccee50912485fc572011211a
045-american-alligator.jpg|5/54/Alligator_mississippiensis_113744549.jpg/960px-Alligator_mississippiensis_113744549.jpg|148968|98cd17325bc9f8e0e197b59c669939340758b1d88037d995f728c676612fccab|f8543b4e52874a9cee3378127934d1cce70fe23f5a4708e8ca1f264d5b134f21
046-king-penguin.jpg|f/fa/King_penguins_at_the_Antarctica_exhibit%2C_Kelly_Tarlton%27s_Sea_Life_Aquarium%2C_Auckland%2C_New_Zealand.jpg/960px-King_penguins_at_the_Antarctica_exhibit%2C_Kelly_Tarlton%27s_Sea_Life_Aquarium%2C_Auckland%2C_New_Zealand.jpg|77399|b0a1acd01d475f5be3d719fcc4d38dfa5cc81799c8b117a4ace205f32b2cb5ca|fe7c19e0275175a30070152f19cb4bda0562bc904f977abe9347d1f8f89315ec
047-flamingo.jpg|1/1c/Reflection_of_the_Flamingo_Hotel_in_front_of_the_Bellagio.jpg/960px-Reflection_of_the_Flamingo_Hotel_in_front_of_the_Bellagio.jpg|227219|b2533ef982e63de133033bcc2ff4a59d8aeff67928666f04673d2e1bf6504a80|127799d2acbafab39216733536f36042253b2713a5bc2f09ace1d37cd45f2af2
048-pelican.jpg|e/e7/Brown_pelican_%28Pelecanus_occidentalis%29_in_flight%2C_Costa_Rica.jpg/960px-Brown_pelican_%28Pelecanus_occidentalis%29_in_flight%2C_Costa_Rica.jpg|48280|9aff657915a0510b3d31b68b2cf9793b1927e1beaccadd3af33fcc4535a87073|e60e1b1b7c20dfc753d6b3a74ca4d5e3fac55dc8fba2b58ee2e1516ba4b38684
049-bald-eagle.jpg|2/2e/Bald_eagle_%28Haliaeetus_leucocephalus%29_at_African_Lion_Safari%2C_Ontario%2C_Canada.jpg/960px-Bald_eagle_%28Haliaeetus_leucocephalus%29_at_African_Lion_Safari%2C_Ontario%2C_Canada.jpg|260950|1c1e70b22c9600d0d637c2724bbb52ffc45a29f65048341655b47f6e39d55d3f|fd790b1efcd3cffd61e04b59276954035eada5a4b09035c1506cac30b67cedfe
050-great-grey-owl.jpg|4/40/Wilhelm_von_Wright_-_Great_Grey_Owl_-_A-2002-636_-_Finnish_National_Gallery.jpg/960px-Wilhelm_von_Wright_-_Great_Grey_Owl_-_A-2002-636_-_Finnish_National_Gallery.jpg|358815|0061d6cc9b6243b92d5fc9541511fc88a0a3d585e824f6528d96ec4f3501c26c|166092960b2a5d54f2a51cdeb6c8f9694865d72432eaa30bc680fda230f4dec0
051-peacock.jpg|e/e4/Male_Peafowl_%28Peacock%29_at_China_National_GeneBank%2C_Shenzhen.jpg/960px-Male_Peafowl_%28Peacock%29_at_China_National_GeneBank%2C_Shenzhen.jpg|248568|93ca610d15c34165845c0798852a0efe23450082523d1311d6cdbc21fcb2ebf6|237dba5a41abfe968556fc4e53c15c22437eaef99e3994e3a4a80ee00e0eb860
052-ostrich.jpg|2/22/Struthio_camelus_%28captive%29_in_Jardim_Zool%C3%B3gico_de_Curitiba.jpg/960px-Struthio_camelus_%28captive%29_in_Jardim_Zool%C3%B3gico_de_Curitiba.jpg|93583|50647e059fe8ab650019777aa4568907d58a2e508ded09137ccf440b7459c7ff|c04c4d782427119a5292e4bc49b49a5b29150886b0885db8216cc40df3bd8638
053-goose.jpg|8/8e/Domesticated_goose_head%2C_Chaguaramal%2C_Venezuela.jpg/960px-Domesticated_goose_head%2C_Chaguaramal%2C_Venezuela.jpg|72084|c1c06ea6a7717ee339d8bfb103b2f3616fca247ee4c73b5cc49e24f69c97bc0f|fd1c5de89d0588843a3121f0ab9883d121af2cb9ca29fd341109479ff59052c5
054-black-swan.jpg|c/cf/Paris%2C_Parc_Montsouris%2C_Cygnus_atratus.jpg/960px-Paris%2C_Parc_Montsouris%2C_Cygnus_atratus.jpg|320625|d3cffe32affda4476bf2c4992fa2a99c4eac56381d96c9b9a459072a5c748d48|38e90ea8d057bb0827f1b0fabb83f3be8b4e910c1d931d3343e4d1dba64afe23
055-hummingbird.jpg|2/2c/Hummingbird_in_a_pine_tree.jpg/960px-Hummingbird_in_a_pine_tree.jpg|57346|02d072c426bb21432c5bdcb2f477398de3eccf457c2db043975720aa3bec22d3|fbcd5a5b15a6f6ed6f93ba1c661110b329f66a1ad6869541319dbf460b116977
056-toucan.jpg|4/4a/Keel-billed_toucan_in_Costa_Rica_01.jpg/960px-Keel-billed_toucan_in_Costa_Rica_01.jpg|166827|e42059e56aa45f0d900a1cff8bc34b2d8d96153882bc6cdd41ebf6988ce96d0e|ad6675e592e78a699ea2d9d4b2ba30b07c2dfcdb517cac49635c5cbbc2141e34
057-macaw.jpg|4/45/Ara_ararauna_portrait_Rhodes.jpg/960px-Ara_ararauna_portrait_Rhodes.jpg|223317|9319fd66416418603f924d02fa8e58dce4de0418c8ba3799230d1c82d5bcdb68|d72f5bbce7710e49c69e82be3d010a038c128abbe86bc04eded989dfe5754ab8
058-rooster.jpg|8/80/Rooster_in_Key_West%2C_Florida.jpg/960px-Rooster_in_Key_West%2C_Florida.jpg|141138|735abcc2367dcfda2e38a5f41791c4d1b937a222763b64ba43d44a15ed6a3b1b|d5e4055b2256a13832e2627e82fb6fb5a16a7e9c76fd6953660d3ebe286477ee
059-hen.jpg|e/e9/Hen_brygge_ubb-kk-2127-1442_xl.jpg/960px-Hen_brygge_ubb-kk-2127-1442_xl.jpg|280049|88cd9693181f484b07bae251137e68f5c3cdbe84f1e4bb44413132ff937f12c2|08aa63a0a5141fa9b13749861f31b1eb8933d66cf4aab73b550292a76627fb5f
060-goldfinch.jpg|8/8d/Carduelis_carduelis_%28Linnaeus%29_European_Goldfinch_-_Ann_Lee_-_107-1973-2.jpg/960px-Carduelis_carduelis_%28Linnaeus%29_European_Goldfinch_-_Ann_Lee_-_107-1973-2.jpg|207236|967b392b249008624168840b221bcece5aeccf3521a6da72775a67c36f8e0289|9d5aca5af3c3d2e2e28ca55f99eb8f73231605affd7aab3db06dca7230d376c8
061-sunflower.jpg|5/52/Helianthus_annuus_%27Tiffany%27_in_the_Jardin_botanique_Roger-Van_den_Hende_1.jpg/960px-Helianthus_annuus_%27Tiffany%27_in_the_Jardin_botanique_Roger-Van_den_Hende_1.jpg|149250|dd7b9445a1051f70e587a759de3063e4d442e53fb88538e1f0d61fb3e36cbaf3|cbd40bf494813a2f2667a778787e861e925dc5d2693e8106d926fadb26e9e4de
062-grand-piano.jpg|d/da/Steinway_grand_piano_-_pedals.jpg/960px-Steinway_grand_piano_-_pedals.jpg|170820|e8d22151c9cec5875c38481f17ac3e5f67e3c7f106264f3c5efa4832600579d9|a40af119294945a81e9431256aec4bbfd609ddca532b0995715e93df5b902943
063-violin.jpg|8/8f/Ginger_Smock%27s_violin%2C_at_the_Smithsonian.jpg/960px-Ginger_Smock%27s_violin%2C_at_the_Smithsonian.jpg|266101|624f7f4e3beda21fd700c37b95ffed7e2488f87b12b4cb5cb012954d7155044f|e878ca6bb179365f6b1bce47cb67ff2e032f1b89dc81b3d05d9189df6734a3d8
064-volcano.jpg|6/63/Copahue_Base_Lake.jpg/960px-Copahue_Base_Lake.jpg|177751|12689a736e1bf40e548562eb44da651b3729ff29d96132dca6e9685bec084fcc|bba2ba07f7618924d88689efc7b6ef7c3038b689d26c857694918b922f63b030
065-accordion.jpg|4/49/Accordion_MET_DP105215.jpg/960px-Accordion_MET_DP105215.jpg|181846|aa1a35e309679a2a03359f3fc274213d3d7038b5100cf4dfcf461896d3db9b99|9e1c25945648de38d29db6d376c254745fc7ef42b41400f49c7e11a55a133708
066-drum-kit.jpg|2/28/Electronic_drum_kit.jpg/960px-Electronic_drum_kit.jpg|91231|9dd63a79b0f0b3299ed6576783f0d73f0c99646b7af157867fba53c6c0e4cd99|f63e7e6c3b8a449bc3768cc792858cddb2687735c5edc834b7a89aba1ac9d23c
067-sandbar.jpg|5/54/TIGER_BAR_IBADAN.jpg/960px-TIGER_BAR_IBADAN.jpg|170670|5784355c7f838b07f19fa6f503e70ca990b46f4315b7cedfa9352746fd2c0b24|e42655fc2bd3e166174167841ea0aaec055e1bd4c7e36b9c9691afb9f74c073f
068-canoe.jpg|f/f0/Te_Paranihi_-_M%C4%81ori_waka_taua_%28war_canoe%29_from_the_Otago_Museum_01.jpg/960px-Te_Paranihi_-_M%C4%81ori_waka_taua_%28war_canoe%29_from_the_Otago_Museum_01.jpg|164181|6da95424b5e01536cb9352aa91c997ce8fd5b158507c34cbb55232021e7906c3|f31385986bacfd08de819a06dead8abdb8f34e57774ed4c7fba903c3e4d8a1a3
069-steam-locomotive.jpg|1/1f/JA1271_crossing_the_Otaki_River.jpg/960px-JA1271_crossing_the_Otaki_River.jpg|197572|3e91dd4b19371955c5e00f41422881f802c0c26d479e808abadf4fb8221e049c|8ecab67baf703fc8da82bb9c03edffbcde602587d6f30d24cc451e8a0ee046b5
070-tram.jpg|2/2f/Moscow_tram_5142_2004-02_71-608K_Novogireyevo_tram_stop.jpg/960px-Moscow_tram_5142_2004-02_71-608K_Novogireyevo_tram_stop.jpg|175426|879ebd5685030ea2dff010e77af131d58aa40d544a851b1d5ec902270c6a8806|738526b74742079cd508fb772ad3ea311a1599fb207cf29c9be9f776bc571120
071-school-bus.jpg|e/ec/Yutong_ZK6739DX_school_bus_in_Du_Fu_Thatched_Cottage.jpg/960px-Yutong_ZK6739DX_school_bus_in_Du_Fu_Thatched_Cottage.jpg|891035|e5a21880e3b1c37c284542d138fb00caae2e003e0b9faf92fc3b54e6d99e0914|06430198bbbcdb2b27f57ef49792b1592cd8ab763110050cc486868b084e85f6
072-fire-engine.jpg|6/63/Fire_engine_at_Aiskew.jpg/960px-Fire_engine_at_Aiskew.jpg|247458|c4fcef70edaa39c93e3b714518a9bf4e3c62211151886635d86df7916df929df|53427984aead62700872168d38a6e4cb1eebc7a5b39133054401254a7f9e6444
073-pickup-truck.jpg|7/73/Toronto_Police_Mounted_Unit_pickup_truck_with_horse_trailer%2C_2017_livery.jpg/960px-Toronto_Police_Mounted_Unit_pickup_truck_with_horse_trailer%2C_2017_livery.jpg|64551|12e54d3e26d5b69b8b6ca857a11746737b58349b78b0b8e70cff42a80b2ef32f|002c2a69492d56c7b30d73eddc4e585793ac8b8f07ff936637accf37e205d480
074-tractor.jpg|3/38/Farmall_560_tractor_VA1.jpg/960px-Farmall_560_tractor_VA1.jpg|280572|72d240a4dca4502904cde502d5f6dbb735407b0a96f63c9c53563bf9048f35b6|3471af0a79074e43c23d2acd09f03fa1b0474219cf5b0af59ac98318c22475eb
075-mountain-bike.jpg|0/0b/MTB_Decathlon_04.jpg/960px-MTB_Decathlon_04.jpg|158069|13d371f88563bbd69dceb5bc3fac7fcf09e334683f19db9609fbd42730b3f529|8037c58e75d2489a494dca2e8bfe1065267573f6be47d7c8b3849564e79fad80
076-motor-scooter.jpg|f/fb/Two_motor_scooters_parked_beside_each_other_at_an_entrance_to_a_park.jpg/960px-Two_motor_scooters_parked_beside_each_other_at_an_entrance_to_a_park.jpg|215735|64e25643adefcb766f300c6303bd72ee70bd801ea3af348fdb252b774b7b5fdd|fb3db51c7dd996ba6e59c97819526fb5c5bb08ac1f09dabcc1928b4b730c0b29
077-airliner.jpg|3/3f/Two_airliners_heading_to_Haneda_over_Ebisu.jpeg/960px-Two_airliners_heading_to_Haneda_over_Ebisu.jpeg|146317|f27470f52de12f0ac4b705d42ceca74bd1488142f2938c1a217a8e37a2f534f3|a5ac68e7ac7e6ac8ad12904f8389dca9a0eeace2aab3bcc743bdc385160ff728
078-hot-air-balloon.jpg|6/69/View_of_Avermaat_and_Meerskant_from_a_hot_air_balloon%2C_Zele%2C_2026.jpg/960px-View_of_Avermaat_and_Meerskant_from_a_hot_air_balloon%2C_Zele%2C_2026.jpg|233991|1bb1a229627d7c1e80d71c0508f9b1b45c9952611ddc27daa0e680f666066108|a69f0f20c12eea4dead16ba2656376798afdddb3c00bced71cf2d8c4f13c4081
079-lighthouse.jpg|d/d9/Lighthouse_Chania_evening_sun.jpg/960px-Lighthouse_Chania_evening_sun.jpg|127270|dac46ddb4ddfbadf189a86c3fc85c33a16215a182488a7a884eaf76a241a0713|4f955ec38b1c2760d1bb0075996b61f2146b33474e312193816ce2e967e868c2
080-suspension-bridge.jpg|8/89/20190417_Zhuilu_Suspension_Bridge-3.jpg/960px-20190417_Zhuilu_Suspension_Bridge-3.jpg|280269|e150cde916af20d9a5d2db032e347259e2a44e0178648c32d026a7403f00addb|865eb0944a5201fcf2895e927f3f291fc7b9f247a0ba49740ea7b79db1497ee2
081-castle.jpg|8/82/San_Carlos_de_la_Barra_Fort%2C_Isla_de_San_Carlos%2C_Estado_Zulia%2C_Venezuela.jpg/960px-San_Carlos_de_la_Barra_Fort%2C_Isla_de_San_Carlos%2C_Estado_Zulia%2C_Venezuela.jpg|120497|1d930a53e28b7ef83df2c6cb0ea07cac00364affcccd897b6065c3e4249bd736|321febefad8b3fc536cc5019d1d6dc01c5e0945a1ee01f847481f82de2b6cd5b
082-windmill.jpg|7/7e/Upminster_Windmill_in_2021.jpg/960px-Upminster_Windmill_in_2021.jpg|347444|fbbc3284724c5868ac51299cd673764602fd8dc459eb4f5a843375ae7d0c1688|c94cb0daf0faae16e47591175885be87db6855d4bf9174d9d59924da16f8151f
083-park-bench.jpg|b/b4/A_bench_at_Hove_Park_2026-11-03.jpg/960px-A_bench_at_Hove_Park_2026-11-03.jpg|384236|a8effc8c92d889446fa46e4d77de93167cee3ee2f32aeb8c94b46106f572e595|8716d14961ea8085340a8a17c1423108d71972105f29adb75f073f2647ce84bc
084-rocking-chair.jpg|2/2f/Rocking_Chair_MET_DP263983.jpg/960px-Rocking_Chair_MET_DP263983.jpg|104659|8f2f6abb92f39be79755d3e63ee4150d1827cc8b04df60e840e1326287ab0479|e27fe3f81a09ddfaab37fe8b2a7583f6ddbab8af1eb49e915ae991c3597c716c
085-bookcase.jpg|2/2d/Public_bookcase_Stadtgarten_Ettlingen.jpg/960px-Public_bookcase_Stadtgarten_Ettlingen.jpg|492459|4aebd133d0494b1c1e19c7f30541ea3d4c4a1433aae6a1f245530fa9e35dee95|54c3ee976a5bde642a10eb5a50f4c95df94fbf89f86c771d001823f0fd95b9fc
086-desk-lamp.jpg|3/3b/Shattered_light_fixture_3.jpg/960px-Shattered_light_fixture_3.jpg|255490|243ba59f408929b7ba4574103c93f91eaae6d5cb61b7c4c8591417a2c61549db|2fd14b86383294303804712000939923829d35decfc98b1ee88cd1908e780728
087-wall-clock.jpg|c/cf/Pendulum_clock_by_Jacob_Kock%2C_antique_furniture_photography%2C_IMG_0931_edit.jpg/960px-Pendulum_clock_by_Jacob_Kock%2C_antique_furniture_photography%2C_IMG_0931_edit.jpg|324390|5453c8968b5f45f0c27f18b00cd47883781e3036e4ce7f61293dc3bb10ffee07|ad1672122b95eb8508e7538a70264562be185ff91fbbac3032217d887272d669
088-teapot.jpg|b/bc/Teapot_MET_DP207945.jpg/960px-Teapot_MET_DP207945.jpg|69254|75e7954e817bf9d204005db9e3de5127247553f808459e688006205dee79baca|28be651d3b1360c4c8c8f26f2f3de1b84ff0e5270ad626fe734507499e821974
089-coffee-mug.jpg|4/46/Coffee_steaming_in_a_mug.jpg/960px-Coffee_steaming_in_a_mug.jpg|112943|d669659f52e9707d1cb143faf6a7c89573dad44c1aa3d106f2bcb37ea74d01f1|32a3015ecff691f8d3eb7900c3fb993b58f16dd931bd9c1a33be987d43504e28
090-wine-bottle.jpg|f/f8/Wine_Bottle_MET_62455.jpg/960px-Wine_Bottle_MET_62455.jpg|106497|cbc3b2b17211b859191017b0e4b8e9b0c48d58b5fa763602820691361d108dd9|54e5a911a9f4e0aebd6549f7945eaea31b7ee80c0afd2644d92808b9f0549459
091-hammer.jpg|d/df/Armorer%27s_Hammer_MET_12.230.2_001feb2014.jpg/960px-Armorer%27s_Hammer_MET_12.230.2_001feb2014.jpg|98442|4740c960f72b84cb0dc93f0462d97bab65642382e9cc8f5b236f3a6a4b52aef3|aec869029e5c351e09586299cadbe5810dd50c199f39d0bcdd2db613b32ed9bb
092-backpack.jpg|a/a1/Plecak_Hiker_50_L_HiMountain.jpg/960px-Plecak_Hiker_50_L_HiMountain.jpg|109814|5938627f841324ba1f20bb92915e635405f08184d37ed44e0736333599d2b23c|68f5bd3eae34995db80717024c8d09325f85ed23f19491dd7a839927b1af9b01
093-basketball.jpg|7/75/Basketball_hitting_a_basketball_goal.jpg/960px-Basketball_hitting_a_basketball_goal.jpg|187665|863a9aa5505c25d98a7ba88d402d4406935dd04aef4f20af3f06a9fd43983712|4bcd228817ea8e5443218eb25a56a70e752ca79044d27f8f8d3a8df23d645725
094-cowboy-hat.jpg|7/7b/White_cowboy_hat_from_Calgary.jpg/960px-White_cowboy_hat_from_Calgary.jpg|336076|825a437b7974683178c6d28dac5020f81f5beb33de2514be4f3e1d6ca3d27861|8535864226560ecc415cf015b472ab0b776e0f8710fc361ca684fa33a820482e
095-typewriter.jpg|9/93/Woodstock_typewriter%2C_1940s%2C_daylight.jpg/960px-Woodstock_typewriter%2C_1940s%2C_daylight.jpg|225459|9d91d58102b60c44014f79b17346265f9ce808edd8f1df454db66bd5f8ac49bd|ef1d473946f600bd1c0731f6aa01af04e126b51c93d5b0cd757e2d168182ad49
096-laptop-computer.jpg|d/d9/Backlit_Laptop_Keyboard.jpg/960px-Backlit_Laptop_Keyboard.jpg|146631|20c7c408f3e70e0c63d5428d35c7fe944ecacb12d1b21b32b51679ad46169f91|ef3effc64c907ab76de7d9832fae70572c6ca2d8cacac8e319fb360ac76bd66a
097-banana.jpg|d/da/Banana_tree_view_at_House.jpg/960px-Banana_tree_view_at_House.jpg|580453|86165ead72696d2a474de253f94423338244a8a6e401f85d698ae9e620b0b922|f7a8200c11c472ede992137d18775613c2ac0315ee7522221fe678270c47fa9b
098-orange-fruit.jpg|3/37/Orange_fruit_%28Citrus_%C3%97_sinensis%29.jpg/960px-Orange_fruit_%28Citrus_%C3%97_sinensis%29.jpg|91415|fe5e4e3a9d62cd16ae9164362462f612ed6336c89f302e88f0c3c52234898c92|269dee5599d30d109a6920bcc52481cc55dddb640da85b02f67dbcb8a95c1284
099-strawberry.jpg|f/fb/Fragaria-Strawberry_flower_25.4.2026.jpg/960px-Fragaria-Strawberry_flower_25.4.2026.jpg|110801|e27e7e172ca74491faf2400c18d81ecabcace1797d4073683090d2f488b24bc7|d219e088ba6cc45af252d1ff2c2816647edea9d3ec4cb8e5e23dd1f2dec184bc
100-pineapple.jpg|3/31/Ananas_%28Ananas_comosus%29_Ananas._Ananas._Ananas._%28titel_op_object%29%2C_RP-T-BR-2017-1-9-64.jpg/960px-Ananas_%28Ananas_comosus%29_Ananas._Ananas._Ananas._%28titel_op_object%29%2C_RP-T-BR-2017-1-9-64.jpg|281896|c705617cbe52f46bd6e594ed04094ceb84c92aff6205433b78b196bacca4a7f0|36cafc63640bd5af4eb490775edb4ba2e715cdd36d3aefcfb0e8b00157d2c02b
"""


def sha(b):
    return hashlib.sha256(b).hexdigest()


def fetch(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60) as r:
        return r.read()


def wheel(name, where):
    url, want = WHEELS[name]
    path = os.path.join(where, url.rsplit("/", 1)[1])
    if not (os.path.exists(path) and sha(open(path, "rb").read()) == want):
        data = fetch(url)
        if sha(data) != want:
            sys.exit(f"BLOCKED: {name} wheel hash differs ({sha(data)})")
        open(path, "wb").write(data)
    target = os.path.join(where, name + "-lib")
    zipfile.ZipFile(path).extractall(target)
    sys.path.insert(0, target)
    return f"{name} from pinned wheel {url.rsplit('/', 1)[1]}"


def modules(where):
    if sys.version_info[:2] != (3, 13):
        sys.exit(f"BLOCKED: Python {sys.version.split()[0]}; run this with the standalone CPython 3.13")
    notes = [wheel("numpy", where), wheel("PIL", where)]
    import numpy
    import PIL
    if (numpy.__version__, PIL.__version__) != (NUMPY_VERSION, PILLOW_VERSION):
        sys.exit(f"BLOCKED: numpy {numpy.__version__}, Pillow {PIL.__version__} imported; pinned "
                 f"{NUMPY_VERSION}, {PILLOW_VERSION}")
    return notes


def preprocess(path):
    import numpy as np
    from PIL import Image
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    img = Image.open(path).convert("RGB")
    w, h = img.size
    scale = 256 / min(w, h)
    img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BILINEAR)
    w, h = img.size
    left, top = (w - 224) // 2, (h - 224) // 2
    img = img.crop((left, top, left + 224, top + 224))
    a = (np.asarray(img, dtype=np.float32) / 255.0 - mean) / std
    return np.ascontiguousarray(a.transpose(2, 0, 1), dtype="<f4")


def prep(out):
    os.makedirs(os.path.join(out, "images"), exist_ok=True)
    notes = modules(out)
    rows = [line.split("|") for line in DATA.split()]
    bad, first = [], True
    for name, path, size, img_sha, _ in rows:
        f = os.path.join(out, "images", name)
        if os.path.exists(f) and sha(open(f, "rb").read()) == img_sha:
            continue
        if not first:
            time.sleep(2)
        first = False
        try:
            data = fetch(THUMB + path)
        except Exception as e:  # noqa: BLE001 - every failure is reported, none is retried silently
            bad.append(f"{name}: {e}")
            continue
        if sha(data) != img_sha or len(data) != int(size):
            bad.append(f"{name}: sha256 {sha(data)[:12]}, {len(data)} bytes")
            continue
        open(f, "wb").write(data)
    if bad:
        print("BLOCKED: images that failed (none substituted):")
        print("\n".join(bad))
        sys.exit(3)
    whole, same, differ, parts = hashlib.sha256(), 0, [], {}
    with open(os.path.join(out, "in.bin"), "wb") as fh:
        for i, (name, _, _, _, t_sha) in enumerate(rows):
            b = preprocess(os.path.join(out, "images", name)).tobytes()
            fh.write(b)
            whole.update(b)
            parts.setdefault(i // 10, []).append(b)
            if sha(b) == t_sha:
                same += 1
            else:
                differ.append(i + 1)
    for k, bs in parts.items():
        with open(os.path.join(out, f"in-{k:02d}.bin"), "wb") as fh:
            fh.write(b"".join(bs))
    print("python", sys.version.split()[0], ";", "; ".join(notes))
    print(f"images {len(rows)}/{len(rows)} hashes ok; tensors equal to the frozen inputs: {same}/{len(rows)}"
          + (f"; differ at {differ[:10]}" if differ else ""))
    print("in.bin sha256", whole.hexdigest(), "(frozen", FROZEN_INPUTS_SHA256[:12] + ")",
          "SAME" if whole.hexdigest() == FROZEN_INPUTS_SHA256 else "DIFFERENT")


def load(path):
    text = open(path).read()
    try:
        outs = json.loads(text)
    except ValueError as e:
        sys.exit(f"BLOCKED: {path} is not JSON ({e}); its first 200 characters: {text[:200]!r}")
    out = next((o for o in outs if o.get("values")), None)
    if out is None:
        sys.exit(f"BLOCKED: {path} holds no output values")
    return out


def report(label, paths):
    modules(os.path.dirname(os.path.abspath(paths[0])))
    import numpy as np
    outs = [load(p) for p in paths]
    out = outs[0]
    dimensions = out.get("dimensions")
    shape = re.fullmatch(r"([1-9][0-9]*)x1000", str(dimensions))
    if not shape:
        sys.exit(f"BLOCKED: expected batch-by-1000 output, got {dimensions!r}")
    rows = int(shape.group(1))
    batches = []
    for path, batch in zip(paths, outs):
        if batch.get("dimensions") != dimensions or batch.get("name") != out.get("name"):
            sys.exit(f"BLOCKED: {path} names a different output or dimensions")
        values = np.asarray(batch["values"], dtype=np.float64)
        if values.shape != (rows * 1000,) or not np.all(np.isfinite(values)):
            sys.exit(f"BLOCKED: {path} needs {rows * 1000} finite output values for {dimensions}")
        batches.append(values.reshape(rows, 1000))
    v = np.concatenate(batches)
    lines = []
    for i, row in enumerate(v):
        top = np.argsort(-row, kind="stable")[:5]
        lines.append(f"{i + 1:03d} " + " ".join(str(int(c)) for c in top) + f" {row[top[0]]:.3f}")
    table = "\n".join(lines) + "\n"
    print(f"# {label} {out.get('name')} {len(outs)}x{out.get('dimensions')}")
    print(table, end="")
    print(f"# {label} values sha256 {sha(v.astype('<f8').tobytes())}")
    print(f"# {label} table sha256 {sha(table.encode())}")


def repeat(d):
    modules(d)
    import numpy as np
    files = [("b10-fp16.engine", "out-fp16-0{}.json")] + [(f"b10-fp16-r{n}.engine", f"out-r{n}-0{{}}.json")
                                                           for n in range(2, 6)]
    lines, arrays, engines = [], [], []
    for n, (engine, outs) in enumerate(files, 1):
        e = os.path.join(d, engine)
        e_sha = sha(open(e, "rb").read()) if os.path.exists(e) else None
        v = None
        try:
            batches = [np.asarray(load(os.path.join(d, outs.format(k)))["values"], dtype=np.float64)
                       for k in (0, 1)]
            if any(batch.shape != (10000,) or not np.all(np.isfinite(batch)) for batch in batches):
                raise ValueError("expected two finite 10x1000 batches")
            v = np.concatenate(batches).reshape(20, 1000)
            output = sha(v.astype('<f8').tobytes())[:16]
        except OSError:
            output = "missing"
        except (TypeError, ValueError, SystemExit):
            output = "invalid"
        lines.append(f"b{n} engine {e_sha[:16] if e_sha else 'missing'} bytes "
                     f"{os.path.getsize(e) if e_sha else 0} outputs {output}")
        if e_sha and v is not None:
            if not arrays:
                baseline_build = n
            engines.append(e_sha)
            arrays.append(v)
    print("# a7 five FP16 builds of one engine, first 20 frozen inputs; outputs as trtexec exports them, to 6 "
          "significant digits")
    print("\n".join(lines))
    if len(arrays) < 2:
        print(f"# a7 only {len(arrays)} complete builds: nothing to compare")
        return
    first = arrays[0]
    diff = max(float(np.max(np.abs(a - first))) for a in arrays[1:])
    top1 = sum(int(np.sum(a.argmax(1) != first.argmax(1))) for a in arrays[1:])
    distinct = len({a.astype("<f8").tobytes() for a in arrays})
    summary = (f"# a7 complete builds {len(arrays)}; distinct engines {len(set(engines))}; distinct output arrays "
               f"{distinct}; max abs difference from build {baseline_build} {diff:.6g}; "
               f"top-1 changes against build {baseline_build} {top1}")
    print(summary)
    print("# a7 lines sha256", sha(("\n".join(lines) + "\n" + summary + "\n").encode()))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "prep":
        prep(sys.argv[2])
    elif len(sys.argv) >= 4 and sys.argv[1] == "report":
        report(sys.argv[2], sys.argv[3:])
    elif len(sys.argv) == 3 and sys.argv[1] == "repeat":
        repeat(sys.argv[2])
    else:
        sys.exit(__doc__)
ACC_EOF
printf '%s  %s\n' f32105b4663c327452aee371ae984cb95daa6c6512155d1df395d0b9024c999f "$S/acc.py" | sha256sum -c | tee "$R/p0-script-check.txt" || exit 1
log p0-network sh -c 'for u in https://github.com/ https://files.pythonhosted.org/ https://thumb.wikimedia.org/ https://media.githubusercontent.com/; do curl -sS -o /dev/null -m 15 -w "%{http_code} $u\n" "$u"; done; true'
cat "$R/p0-network.txt"
log p1-python box 300 curl -fsSL -o "$S/py313.tgz" https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.13.18%2B20261201-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz
printf '%s  %s\n' 13df21530cd9a7b6eb08dc9ee3d8a20ddfc68bf4ab8b06c209d026d59a893291 "$S/py313.tgz" | sha256sum -c > "$R/p1-python-check.txt" && mkdir -p "$S/py313" && tar -xzf "$S/py313.tgz" -C "$S/py313" || exit 1; cat "$R/p1-python-check.txt"
PY="$S/py313/python/bin/python3.13"
log p2-prep box 900 "$PY" "$S/acc.py" prep "$A"
cat "$R/p2-prep.txt"
[ "$(tail -n 1 "$R/p2-prep.txt")" = "exit 0" ] || exit 1
[ -f "$R/model.onnx" ] || log p3-fetch box 600 curl -sSfL --retry 3 -o "$R/model.onnx" https://media.githubusercontent.com/media/onnx/models/main/validated/vision/classification/resnet/model/resnet50-v1-12.onnx
printf '%s  %s\n' 3f03fdef724b22947eed826f1eef1dc5c34151bb4c37d634f1db89dfa2dd1526 "$R/model.onnx" | sha256sum -c | tee "$R/p3-model-check.txt" || exit 1
# The native-output procedure reuses only the public, hash-checked preparation.
# Its predeclared policies and whole-block clock are managed before this paste.
if [ "${ACCURACY_PREP_ONLY:-0}" = 1 ]; then
    seal P-PREP
    (cd "$S" && sha256sum -c block-P-PREP.sha256) || exit 1
    echo "Public inputs and model prepared; no candidate engine built."
    exit 0
fi
T=/usr/src/tensorrt/bin/trtexec

# Keep failed command output for diagnosis. Only promote files from a successful command.
build_engine() {
    local engine=$1 limit=$2 logfile=$3 rc
    box "$limit" "$T" --onnx="$R/model.onnx" --fp16 --shapes=data:10x3x224x224 \
        --saveEngine="$engine.partial" > "$logfile" 2>&1
    rc=$?
    printf 'exit %s\n' "$rc" >> "$logfile"
    [ "$rc" -eq 0 ] && [ -s "$engine.partial" ] && mv "$engine.partial" "$engine"
}

infer_batch() {
    local engine=$1 k=$2 output=$3 logfile=$4 rc
    box 120 "$T" --loadEngine="$engine" --shapes=data:10x3x224x224 --loadInputs=data:"$A/in-$k.bin" \
        --exportOutput="$output.partial" --iterations=1 --warmUp=0 --duration=0 > "$logfile" 2>&1
    rc=$?
    printf 'exit %s\n' "$rc" >> "$logfile"
    echo "run $k exit $rc"
    [ "$rc" -eq 0 ] && [ -s "$output.partial" ] && mv "$output.partial" "$output"
}

engine="$A/b10-fp16.engine"
if ! build_engine "$engine" 1200 "$R/p4-build-fp16.txt"; then
    seal P
    exit 1
fi
sha256sum "$engine" | tee "$R/p4-engine-sha256.txt" || exit 1
for k in 00 01 02 03 04 05 06 07 08 09; do
    if ! infer_batch "$engine" "$k" "$A/out-fp16-$k.json" "$R/p5-run-$k.txt" >> "$R/p5-runs.txt"; then
        cat "$R/p5-runs.txt"
        seal P
        exit 1
    fi
done
cat "$R/p5-runs.txt"
"$PY" "$S/acc.py" report fp16 "$A"/out-fp16-0?.json | tee "$R/p6-fp16-table.txt" || exit 1
seal P
# The public seal helper prints a date even on tar failure. Verify the A6 archive before starting A7.
(cd "$S" && sha256sum -c block-P.sha256) || exit 1

for n in 2 3 4 5; do
    engine="$A/b10-fp16-r$n.engine"
    if ! build_engine "$engine" 600 "$R/p7-build-r$n.txt"; then
        echo "build $n incomplete" >> "$R/p7-runs.txt"
        continue
    fi
    for k in 00 01; do
        echo "build $n" >> "$R/p7-runs.txt"
        infer_batch "$engine" "$k" "$A/out-r$n-$k.json" "$R/p7-run-r$n-$k.txt" >> "$R/p7-runs.txt" || break
    done
done
cat "$R/p7-runs.txt"
"$PY" "$S/acc.py" repeat "$A" | tee "$R/p7-repeat.txt" || exit 1
seal P7
(cd "$S" && sha256sum -c block-P7.sha256) || exit 1
PUBLIC_ACCURACY_BLOCK
else
    echo "ACCURACY_SECONDS must be a positive whole number of seconds." >&2
    false
fi
