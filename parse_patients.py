#!/usr/bin/env python3
"""Parse 88-patient clinical evaluation text into a structured CSV/XLSX."""

import re
import csv
import io

RAW = r"""
PATIENT 1 (46 y) M
US scan
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS Scan:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
Incidental finding: Normal appearance of gallbladder and rll

PATIENT 2 (37 y) M
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free. The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen. The pancreas, spleen and aorta are unremarkable.
CUS Scan:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 3 (42 y) M
US Scan
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 160 ml.
The prostate has an estimated volume o 26 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 100 ml. Bladder wall measures 4.4 mm
The prostate has an estimated volume of 28 ml.

PATIENT 4 (80 y) F
US Scan:
Community clinic note (XaIkM)
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
ScanAdvamce:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen. Though there is a calcification superior to the right kidney.
Incidental finding of hepatic steatosis

PATIENT 5 (57 y) M
US scan
The liver is normal in size, shape and echotexture. There is a 34 mm hyperechoic avascular lesion, in keeping with a heamangioma in the RLL. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
CUS:
The Rt kidney cannot be seen due to user error, user scan lung.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 6 (40 y) M
US scan:
Community clinic note (XaIkM)
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
Incidental finding of hepatic steatosis.

PATIENT 7 (48 y) M
US Scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
Incidental finding of hepatic steatosis.

PATIENT 8 (45 y) M
US Scan
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is subopetimally filled (56 ml) and cannot be fully evaluated, though patient says he needs to void.
The prostate has an estimated volume of 22 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is subopetimally filled (56 ml) and cannot be fully evaluated, though patient says he needs to void.
The prostate has an estimated volume of 22 ml.

PATIENT 9 (55 y) M
US scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is tsuboptimally filled (10 ml) will rebook for pre/post void
The prostate has an estimated volume of 18 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is empty and cannot be evaluated.

PATIENT 10 (37 y) F
US Scan:
Community clinic note (XaIkM)
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is suboptimally filled (66 ml) and cannot be evaluated, will rebook for pre/post bladder
CUS
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder contains 60 ml.

PATIENT 11 (37 y) F
US scan
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free. The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen. The pancreas, spleen and aorta are unremarkable.
CUS:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
Incidental finding of hepatic steatosis

PATIENT 12 (62 y) F
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free. The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free. The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 13 (51 y) M
US scan
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 14 (44 y) M
US scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free. The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen. The pancreas, spleen and aorta are unremarkable.
CUS:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.

PATIENT 15 (46 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable. Limited views due to bloating
CUS:
The RLL is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney could not be visualised due to bowel gas.

PATIENT 16 (30 y) M
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen.
The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 17 (40 y) F
US Scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 18 (31 y) F
US scan:
The liver is slightly hyperechoic echotexture, in keeping with mild hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 19 (42 y) M
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
The bladder is thin walled and contains 611 ml. There is a post void volume of 37 ml.
The prostate has an estimated volume of 17 ml.
CUS:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder contains 522 ml. The prostate measures 17 ml.

PATIENT 20 (31 y) F
US Scan
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The patient voided prior to scan, there is a post void volume of 150 ml
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The patient voided prior to scan, there is a post void volume of 158 ml

PATIENT 21 (37 y) F
Us scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 500 ml. There is a post void volume of 6.5 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 514 ml. There is a post void volume of 4 ml.

PATIENT 22 (32 y) F
US scan
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 267 ml. There is a post void volume of 2 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 170ml.

PATIENT 23 (28 y) F
US Scan
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in shape and echotexture though appears small measuring 5.8 cm. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 260 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in shape and echotexture though appears small measuring 5 cm. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 226 ml.

PATIENT 24 (45 y) M
Us Scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is empty due to stoma.
The prostate could not be visualised due to empty bladder.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is empty due to stoma.
The prostate could not be visualised due to empty bladder.

PATIENT 25 (45 y) F
US Scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 240 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 240 ml.
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.

PATIENT 26 (79 y) F
US scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is empty (20ml)
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is empty

PATIENT 27 (45 y) M
US scan
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. There is a 7 mm non shadow producing calculi in the lower pole
The bladder is thin walled and contains 200 ml.
The prostate has an estimated volume of 10 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. There is a 8 mm non shadow producing calculi in the lower pole
The bladder is thin walled and contains 130 ml.
The prostate has an estimated volume of 17 ml.

PATIENT 28 (36 y) F
Us scan
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen. PSV 60 cm/s
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen. PSV 74 cm/s
The bladder is suboptimally filled (15) and cannot be evaluated
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is suboptimally filled (15) and cannot be evaluated

PATIENT 29 (25 y) M
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:

PATIENT 30 (42 y) F
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size with corticomedullary differentiation loss. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The kidneys are normal in size with corticomedullary differentiation loss. No hydronephrosis. No foci seen.

PATIENT 31 (26 y) M
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 32 (65 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and is filled with small <2 mm calculi.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and is filled with small <2 mm calculi.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 33 (54 y) F
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 34 (57 y) F
US Scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 35 (53 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The head of pancreas and spleen are unremarkable.

PATIENT 36 (48 y) M
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains multiple calculi, measuring on avg 8 mm.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas and aorta are unremarkable. The spleen is enlarged, measuring 14 cm.
There is a 10 mm lipoma in the RIF
CUS:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 37 (38 y) M
US scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 38 (48 y) F
US scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 39 (45 y) M
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 40 (45 y) F
US scan
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 41 (37 y) M
US scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas and aorta are unremarkable. The spleen is enlarged measuring 13.6 cm
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is foci free and appears almost collapsed as patient did not fast.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is enlarged.

PATIENT 42 (54 y) F
Us Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
The bladder is thin walled and contains 283 ml
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is collapsed.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.
The bladder is thin walled and contains 285 ml

PATIENT 43 (49 y) F
US Scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 248 ml. There is a post void volume of 36 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 232 ml.
Incidental finding of hepatic steatosis

PATIENT 44 (45 y) M
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains a 2 mm polyp
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains a 2.7 mm polyp
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 45 (42 y) F
Us scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is empty and cannot be evaluated. Incidental finding of hepatic steatosis found
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is empty and cannot be evaluated. Incidental finding of hepatic steatosis found

PATIENT 46 (78 y) F
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 47 (30 y) F
US Scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is empty and cannot be evaluated.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is empty and cannot be evaluated.

PATIENT 48 (44 y) F
US scan:
Community clinic note (XaIkM)
The liver is normal in size, shape and echotexture. Heamangioma seen measuring 18 mm. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is collapsed and cannot be evaluated
The kidneys are normal in size, shape and echotexture. The right renal pelvis is dilated (20 mm) as well as the proximal ureter. No foci seen.
The pancreas, spleen and aorta are unremarkable.
The bladder is collapsed and cannot be evaluated
CUS:
The rll is normal in size, shape and echotexture. Heamangioma seen measuring 18 mm. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is collapsed and cannot be evaluated
The kidneys are normal in size, shape and echotexture. The right renal pelvis is dilated (17 mm) as well as the proximal ureter. No foci seen.
The spleenis unremarkable.
The bladder is collapsed and cannot be evaluated

PATIENT 49 (78 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains a 18 mm calculi.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains a 18 mm calculi.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 50 (51 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 51 (91 y) M
US scan:
Community clinic note (XaIkM)
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains mltiple 4 mm calculi
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains mltiple 4 mm calculi
The spleen is unremarkable.

PATIENT 52 (23 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 53 (28 y) M
US scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 54 (42 y) F
Us scan:
The right kidney is normal in size, shape and echotexture. Mild hydronephrosis grade 1. No foci seen.
The left kidney is normal in size, shape and echotexture. Mild hydronephrosis grade 1. No foci seen.
The bladder is thin walled and contains 500 ml. Post void the contains 22 ml.
CUS:
The right kidney is normal in size, shape and echotexture. Mild hydronephrosis grade 1. No foci seen.
The left kidney is normal in size, shape and echotexture. Mild hydronephrosis grade 1. No foci seen.
The bladder is thin walled and contains 500 ml.

PATIENT 55 (52 y) F
US scan:
Community clinic note (XaIkM)
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The patient voided prior to scan, there is a post void volume of 3 ml.

PATIENT 56 (55 y) F
Us scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 330 ml. There is a post void volume of 1.5 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 330 ml.

PATIENT 57 (34 y) M
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 650 ml. There is a post void volume of 7 ml.
The prostate has an estimated volume of 17 ml. There are 2 calcifications seen in the prostate, measuring 5 and 7mm, this is rare in men under 40 and may represent prostatitis
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 650 ml.
The prostate has an estimated volume of 17 ml. There are 2 calcifications seen in the prostate, measuring 5 and 7mm, this is rare in men under 40 and may represent prostatitis

PATIENT 58 (37 y) F
Us scan
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 260 ml. Fatty liver seen.
CUS:
Limited views of right kidney due to fatty liver shadowing.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 260 ml. Fatty liver seen.

PATIENT 59 (38 y)
Us scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free. The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen. The pancreas, spleen and aorta are unremarkable.
The bladder is thin walled and contains 300ml.
The prostate has an estimated volume of 8 ml.

PATIENT 60 (57 y) M
Us Scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The patient voided prior to scan, there is a post void volume of 35 ml.
The prostate has an estimated volume of 60 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The patient voided prior to scan, there is a post void volume of 35 ml.
The prostate has an estimated volume of 60 ml.

PATIENT 61 (47 y) M
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 62 (29 y) M
US scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 270 ml. There is a post void volume of 3.5 ml.
The prostate has an estimated volume of 7 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 270 ml.
The prostate has an estimated volume of 7 ml.

PATIENT 63 (52 y) M
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The right kidney are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The right kidney are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 64 (37 y) F
US scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is suboptimally filled and cannot be evaluated (36 ml).
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is suboptimally filled and cannot be evaluated (36 ml).

PATIENT 65 (55 y) F
US Scan:
The liver is normal in size, shape and echotexture. There are 5 calcifications in the rll, the largest measures 12mm. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
Patient voided prior to scan, there is a post void volume of 133 ml.

PATIENT 66 (58 y) M
US Scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen. R PSV = 52 cm/s L PSV 50 cm/s
The pancreas, spleen and aorta are unremarkable.
The bladder is thin walled and contains 250 ml.
The prostate has an estimated volume of 64 ml.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
The bladder is thin walled and contains 250 ml.
The prostate has an estimated volume of 64 ml.

PATIENT 67 (51 y) M
Us scan:
Community clinic note (XaIkM)
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 68 (68 y) F
US scan:
The liver is normal in size, shape and echotexture. Hemangioma seen in segment VII measuring 18 mm. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 69 (48 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 70 (65 y) M
US scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains a 2.3 mm polyp.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 71 (33 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. 18 mm renal cyst seen on the left
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 72 (40 y) F
US scan
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 73 (52 y) F
US Scan:
Limited views due to pt body habitus
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.

PATIENT 74 (38 y) M
US scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
The bladder is suboptimally filled (23 ml)
The prostate has an estimated volume of 16 ml.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.
The bladder is suboptimally filled (23 ml)
The prostate has an estimated volume of 16 ml.

PATIENT 75 (30 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 76 (39 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 77 (39 y) F
USscan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 78 (36 y) F
US scan:
The liver is slightly hyperechoic echotexture, in keeping with mild hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:

PATIENT 79 (43 y) M
US scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 80 (50 y) F
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 81 (90 y) M
US scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains multiple calculi on average measuring 5 mm.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
The bladder is suboptimally filled and cannot be evaluated.
The prostate has an estimated volume of 13 ml.
CUS:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is suboptimally filled and cannot be evaluated.

PATIENT 82 (25 y) M
Us scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen. Rt PSV = 73 cm/s Lt PSV = 74 cm/s
The pancreas, spleen and aorta are unremarkable.
The bladder is thin walled and contains 300 ml.
The prostate has an estimated volume of 23 ml.
CUS:
The rll is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
The bladder is thin walled and contains 300 ml.
The prostate has an estimated volume of 23 ml.

PATIENT 83 (43 y) M
US scan:
The liver is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The rll is enlarged with coarse hyperechoic echotexture, in keeping with hepatic steatosis. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.

PATIENT 84 (48 y) F
US scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 470 ml. There is a post void volume of 16 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 470 ml.

PATIENT 85 (32 y) M
Us Scan:
Community clinic note (XaIkM)
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and foci free.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas, spleen and aorta are unremarkable.
CUS:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The spleen is unremarkable.

PATIENT 86 (25 y) F
US Scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen. PSV 50 cm/s
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen. PSV 66 cm/s
The bladder is suboptimally filled and cannot be evaluated.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is suboptimally filled and cannot be evaluated.

PATIENT 87 (55 y) M
US scan:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The left kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 230 ml., however the distal ureters do seem dilated.
The prostate has an estimated volume of 26 ml.
CUS:
The right kidney is normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The bladder is thin walled and contains 230 ml., however the distal ureters do seem dilated.
The prostate has an estimated volume of 26 ml.

PATIENT 88 (48 y) M
US Scan:
The liver is normal in size, shape and echotexture. No focal lesions seen. The portal vein and hepatic veins are patent and show normal flow. There is no intra or extra hepatic dilatation. The gallbladder is thin walled and contains multiple calculi, measuring on avg 8 mm.
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
The pancreas and aorta are unremarkable. The spleen is enlarged, measuring 14 cm.
There is a 10 mm lipoma in the RIF
CUS:
The kidneys are normal in size, shape and echotexture. No hydronephrosis. No foci seen.
"""

# ── helpers ──────────────────────────────────────────────────────────────────

def extract_volume(text, label_pattern):
    """Return first integer/float matching '<label>…<number> ml'."""
    m = re.search(label_pattern + r'[\s\S]{0,80}?(\d+(?:\.\d+)?)\s*ml', text, re.IGNORECASE)
    return m.group(1) if m else ""

def kidney_status(text):
    """Summarise kidney findings."""
    t = text.lower()
    findings = []
    if re.search(r'hydronephrosis grade', t):
        g = re.search(r'hydronephrosis grade\s*(\d)', t)
        findings.append(f"Hydronephrosis grade {g.group(1) if g else '?'}")
    if re.search(r'(?<!no )hydronephrosis', t):
        if not any('hydronephrosis grade' in f.lower() for f in findings):
            findings.append("Hydronephrosis")
    if re.search(r'renal cyst', t):
        findings.append("Renal cyst")
    if re.search(r'calculi|calcification.*kidney|kidney.*calcif', t):
        findings.append("Renal calculi")
    if re.search(r'cannot be seen|not visualis|user error', t):
        findings.append("Not visualised")
    if re.search(r'limited views.*kidney|kidney.*limited', t):
        findings.append("Limited views")
    if re.search(r'corticomedullary differentiation loss', t):
        findings.append("CMD loss")
    if re.search(r'appears small|small kidney', t):
        m = re.search(r'measuring\s*([\d.]+)\s*cm', t)
        findings.append(f"Small ({m.group(1)} cm)" if m else "Small")
    if re.search(r'renal pelvis is dilated', t):
        m = re.search(r'dilated\s*\((\d+)\s*mm\)', t)
        findings.append(f"Pelvis dilated {m.group(1)} mm" if m else "Pelvis dilated")
    return "; ".join(findings) if findings else "Normal"

def liver_status(text):
    t = text.lower()
    if re.search(r'steatosis', t):
        mild = 'mild' in t or 'slightly hyperechoic' in t
        return "Mild steatosis" if mild else "Steatosis"
    if re.search(r'heamangioma|hemangioma', t):
        m = re.search(r'(?:heamangioma|hemangioma)\s*[\w\s]*measuring\s*([\d.]+)\s*mm', t)
        return f"Haemangioma {m.group(1)} mm" if m else "Haemangioma"
    if re.search(r'calcification', t) and re.search(r'rll|liver', t):
        return "Liver calcifications"
    if re.search(r'normal.*liver|liver.*normal|rll.*normal|normal.*rll', t):
        return "Normal"
    if re.search(r'rll|liver', t):
        return "Present (see notes)"
    return ""

def gb_status(text):
    t = text.lower()
    if re.search(r'calculi.*gallbladder|gallbladder.*calculi|filled with.*calculi', t):
        m = re.search(r'([\d<]+\s*mm)\s*calculi', t)
        return f"Calculi {m.group(1)}" if m else "Calculi"
    if re.search(r'polyp', t):
        m = re.search(r'([\d.]+)\s*mm\s*polyp', t)
        return f"Polyp {m.group(1)} mm" if m else "Polyp"
    if re.search(r'collapsed', t):
        return "Collapsed"
    if re.search(r'thin walled.*foci free|foci free', t):
        return "Normal"
    return ""

def spleen_status(text):
    t = text.lower()
    if re.search(r'spleen is enlarged|spleen enlarged', t):
        m = re.search(r'measuring\s*([\d.]+)\s*cm', t)
        return f"Enlarged {m.group(1)} cm" if m else "Enlarged"
    if re.search(r'unremarkable|normal', t):
        return "Normal"
    return ""

def bladder_vol(text):
    t = text.lower()
    if re.search(r'empty|stoma|cannot be evaluated|collapsed', t):
        if re.search(r'post void|pvr', t):
            pass  # has a PVR reading even if voided
        elif not re.search(r'\d+\s*ml', t):
            return "Empty/not evaluated"
    m = re.search(r'(?:contains|contains a?|volume of|pvr|post void volume of)\s+([\d.]+)\s*ml', t, re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r'([\d.]+)\s*ml', t)
    return m.group(1) if m else ""

def prostate_vol(text):
    m = re.search(r'prostate\s+(?:has an estimated volume of|measures?|volume of)\s*([\d.]+)\s*ml', text, re.IGNORECASE)
    return m.group(1) if m else ""

def pvr(text):
    m = re.search(r'post void(?:\s+volume)?(?:\s+of)?\s*([\d.]+)\s*ml', text, re.IGNORECASE)
    return m.group(1) if m else ""

def other_findings(text, scan_type):
    t = text.lower()
    notes = []
    if re.search(r'lipoma', t):
        notes.append("Lipoma RIF 10 mm")
    if re.search(r'distal ureter.*dilated|ureters.*dilated', t):
        notes.append("Distal ureters dilated")
    if re.search(r'prostatitis', t):
        notes.append("Possible prostatitis (calcifications)")
    if re.search(r'fatty liver shadowing|fatty live r', t):
        notes.append("Fatty liver limiting views")
    if scan_type == 'us' and re.search(r'limited views due to bloat', t):
        notes.append("Limited views (bloating)")
    if re.search(r'limited views due to.*body habitus', t):
        notes.append("Limited views (body habitus)")
    if re.search(r'user error|user scan lung', t):
        notes.append("User error (Rt kidney missed)")
    if re.search(r'calcification superior to right kidney', t):
        notes.append("Calcification superior to Rt kidney")
    if re.search(r'incidental finding', t):
        inc = re.search(r'incidental finding[:\s]*([\w\s,]+)', t)
        if inc:
            notes.append(f"Incidental: {inc.group(1).strip()[:60]}")
    return "; ".join(notes)

# ── split into patient blocks ─────────────────────────────────────────────────

PATIENT_RE = re.compile(
    r'PATIENT\s+(\d+)\s+\((\d+)\s*y\)\s*([MF]?)',
    re.IGNORECASE
)
CUS_SPLIT_RE = re.compile(
    r'\b(CUS\s*(?:Scan)?:?|ScanAdvamce:)',
    re.IGNORECASE
)

blocks = re.split(r'(?=PATIENT\s+\d+)', RAW.strip())
blocks = [b.strip() for b in blocks if b.strip() and re.match(r'PATIENT\s+\d+', b.strip(), re.IGNORECASE)]

rows = []

for block in blocks:
    header_m = PATIENT_RE.match(block)
    if not header_m:
        continue
    num = int(header_m.group(1))
    age = header_m.group(2)
    sex = header_m.group(3).upper() or "?"

    # Split at first CUS marker
    cus_m = CUS_SPLIT_RE.search(block)
    if cus_m:
        us_text = block[:cus_m.start()]
        cus_text = block[cus_m.start():]
    else:
        us_text = block
        cus_text = ""

    row = {
        "Patient": num,
        "Age": int(age),
        "Sex": sex,
        # US
        "US_Liver": liver_status(us_text),
        "US_Gallbladder": gb_status(us_text),
        "US_Kidneys": kidney_status(us_text),
        "US_Bladder_ml": bladder_vol(us_text),
        "US_PVR_ml": pvr(us_text),
        "US_Prostate_ml": prostate_vol(us_text),
        "US_Spleen": spleen_status(us_text),
        "US_Other": other_findings(us_text, 'us'),
        # CUS
        "CUS_Liver": liver_status(cus_text) if cus_text else "No CUS",
        "CUS_Gallbladder": gb_status(cus_text) if cus_text else "",
        "CUS_Kidneys": kidney_status(cus_text) if cus_text else "No CUS",
        "CUS_Bladder_ml": bladder_vol(cus_text) if cus_text else "",
        "CUS_PVR_ml": pvr(cus_text) if cus_text else "",
        "CUS_Prostate_ml": prostate_vol(cus_text) if cus_text else "",
        "CUS_Spleen": spleen_status(cus_text) if cus_text else "",
        "CUS_Other": other_findings(cus_text, 'cus') if cus_text else "",
    }

    # Concordance assessment
    discordant = []
    # Kidneys
    if row["US_Kidneys"] != row["CUS_Kidneys"] and row["CUS_Kidneys"] not in ("No CUS", ""):
        discordant.append(f"Kidneys: US={row['US_Kidneys']} / CUS={row['CUS_Kidneys']}")
    # Liver
    if row["US_Liver"] != row["CUS_Liver"] and row["CUS_Liver"] not in ("No CUS", ""):
        discordant.append(f"Liver: US={row['US_Liver']} / CUS={row['CUS_Liver']}")
    # Bladder volume (>20 ml difference)
    try:
        ub = float(row["US_Bladder_ml"])
        cb = float(row["CUS_Bladder_ml"])
        if abs(ub - cb) > 20:
            discordant.append(f"Bladder: US={ub} ml / CUS={cb} ml (diff={abs(ub-cb):.0f})")
    except (ValueError, TypeError):
        pass
    # Prostate volume (>5 ml difference)
    try:
        up = float(row["US_Prostate_ml"])
        cp = float(row["CUS_Prostate_ml"])
        if abs(up - cp) > 5:
            discordant.append(f"Prostate: US={up} ml / CUS={cp} ml (diff={abs(up-cp):.0f})")
    except (ValueError, TypeError):
        pass

    row["Concordant"] = "N" if discordant else "Y"
    row["Discordant_Details"] = "; ".join(discordant)
    rows.append(row)

# ── write CSV ─────────────────────────────────────────────────────────────────

OUTPUT = "/tmp/clinical_evaluation_88pts.csv"
FIELDS = [
    "Patient","Age","Sex",
    "US_Liver","US_Gallbladder","US_Kidneys","US_Bladder_ml","US_PVR_ml","US_Prostate_ml","US_Spleen","US_Other",
    "CUS_Liver","CUS_Gallbladder","CUS_Kidneys","CUS_Bladder_ml","CUS_PVR_ml","CUS_Prostate_ml","CUS_Spleen","CUS_Other",
    "Concordant","Discordant_Details"
]

with open(OUTPUT, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=FIELDS)
    w.writeheader()
    w.writerows(rows)

print(f"Written {len(rows)} rows to {OUTPUT}")

# ── quick summary ─────────────────────────────────────────────────────────────

concordant = sum(1 for r in rows if r["Concordant"] == "Y")
discordant_list = [r for r in rows if r["Concordant"] == "N"]
print(f"\nSummary: {concordant}/{len(rows)} concordant ({100*concordant/len(rows):.1f}%)")
print(f"Discordant cases ({len(discordant_list)}):")
for r in discordant_list:
    print(f"  P{r['Patient']} ({r['Age']}y {r['Sex']}): {r['Discordant_Details']}")

# ── also write XLSX if openpyxl available ─────────────────────────────────────

try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Clinical Evaluation"

    header_fill = PatternFill("solid", fgColor="2E74B5")
    header_font = Font(bold=True, color="FFFFFF", size=10)
    us_fill   = PatternFill("solid", fgColor="DDEEFF")
    cus_fill  = PatternFill("solid", fgColor="DDF0DD")
    disc_fill = PatternFill("solid", fgColor="FFE0E0")

    ws.append(FIELDS)
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    for r in rows:
        ws.append([r[f] for f in FIELDS])

    # colour US cols light blue, CUS light green, discordant rows light red
    for row_idx, r in enumerate(rows, start=2):
        for col_idx, field in enumerate(FIELDS, start=1):
            cell = ws.cell(row=row_idx, column=col_idx)
            if field.startswith("US_"):
                cell.fill = us_fill
            elif field.startswith("CUS_"):
                cell.fill = cus_fill
            if r["Concordant"] == "N":
                cell.fill = disc_fill  # override with red for discordant rows

    # set col widths
    widths = {"Patient":8,"Age":6,"Sex":5,"Concordant":11,"Discordant_Details":55}
    for col_idx, field in enumerate(FIELDS, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = widths.get(field, 22)

    # freeze header
    ws.freeze_panes = "A2"

    XLSX_OUT = "/tmp/clinical_evaluation_88pts.xlsx"
    wb.save(XLSX_OUT)
    print(f"\nXLSX written to {XLSX_OUT}")
except ImportError:
    print("openpyxl not available; CSV only")

# print first few rows for visual check
print("\n--- First 5 rows (selected cols) ---")
for r in rows[:5]:
    print(f"P{r['Patient']:2d} {r['Age']}y {r['Sex']} | US-kidney:{r['US_Kidneys']:20s} CUS-kidney:{r['CUS_Kidneys']:20s} | Bladder US:{r['US_Bladder_ml']} CUS:{r['CUS_Bladder_ml']} | Prostate US:{r['US_Prostate_ml']} CUS:{r['CUS_Prostate_ml']}")
