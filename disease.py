"""Plant disease detection (leaf photo -> disease name, confidence, advice).

Model: your friend's checkpoint "best_domain_adapted_model" = timm 'tf_efficientnetv2_b0', 38 PlantVillage-style classes.
Put it in  server/models/best_domain_adapted_model/   (the folder you get by unzipping best_domain_adapted_model_pth.zip)
or as  server/models/best_domain_adapted_model.pth.  Needs:  pip install torch torchvision timm pillow numpy

The weights are read with a small SAFE reader (it only accepts tensors and plain numbers, never runs code from the file).
Self-test from a terminal:   python disease.py path/to/leaf.jpg
"""
import collections, io, json, os, pickle, threading, zipfile
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.environ.get("DISEASE_MODEL", os.path.join(HERE, "models", "best_domain_adapted_model"))
IMG_SIZE = int(os.environ.get("DISEASE_IMG_SIZE", 224))     # ask your friend which size was used in training/validation
MEAN, STD = (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)     # ImageNet statistics (timm default for this model)
CONF_MIN = float(os.environ.get("DISEASE_CONF_MIN", 0.60))   # below this the answer is "not confident"

_DT = {"FloatStorage": np.float32, "DoubleStorage": np.float64, "HalfStorage": np.float16, "LongStorage": np.int64,
       "IntStorage": np.int32, "ShortStorage": np.int16, "CharStorage": np.int8, "ByteStorage": np.uint8, "BoolStorage": np.bool_}


# ------------------------------------------------------------------ safe checkpoint reader (no torch needed)
class _Storage:
    def __init__(self, name): self.__name__ = name


class _Reader(pickle.Unpickler):
    """Allows only what a plain PyTorch checkpoint contains: dicts, numbers, strings and tensors."""
    def find_class(self, module, name):
        if module == "torch._utils" and name in ("_rebuild_tensor_v2", "_rebuild_tensor"):
            return lambda storage, offset, size, stride, *a: ("T", storage, int(offset), tuple(size), tuple(stride))
        if module == "torch" and name.endswith("Storage"):
            return _Storage(name)
        if module == "collections" and name == "OrderedDict":
            return collections.OrderedDict
        raise pickle.UnpicklingError(f"checkpoint wants {module}.{name}, which is not allowed")

    def persistent_load(self, pid):
        return ("S", pid[1].__name__, str(pid[2]), int(pid[4]))


def read_checkpoint(path):
    """Returns (meta dict, {tensor name: numpy array}) from an extracted folder or a .pth zip."""
    if os.path.isdir(path):
        base = path
        rd = lambda rel: open(os.path.join(base, rel), "rb").read()
    else:
        z = zipfile.ZipFile(path)
        prefix = z.namelist()[0].split("/")[0]
        rd = lambda rel: z.read(f"{prefix}/{rel}")
    obj = _Reader(io.BytesIO(rd("data.pkl"))).load()
    cache = {}

    def tensor(t):
        _, st, off, size, stride = t
        _, dtname, key, numel = st
        if key not in cache:
            cache[key] = np.frombuffer(rd(f"data/{key}"), dtype=_DT[dtname])
        a = cache[key]
        n = int(np.prod(size)) if size else 1
        flat = a[off:off + n]
        if len(flat) != n: raise ValueError(f"tensor data too short in storage {key}")
        return flat.reshape(size) if size else flat.reshape(())

    sd = collections.OrderedDict((k, tensor(v)) for k, v in obj["model_state_dict"].items())
    meta = {k: v for k, v in obj.items() if k != "model_state_dict"}
    return meta, sd


# ------------------------------------------------------------------ label helpers and advice
def pretty(label):
    crop, _, disease = label.partition("___")
    fix = lambda s: s.replace("_", " ").strip().replace("  ", " ")
    return fix(crop), fix(disease)


# Active irrigation crop -> the model's crop name (None = not covered by this model)
CROP_MAP = {"maize": "Corn (maize)", "soybean": "Soybean", "wheat": None, "rice": None, "cotton": None}

ADVICE = {
 "Apple|Apple scab": ("Fungal disease (Venturia). Olive-brown scabby spots on leaves and fruit, worse in cool, wet spring weather.",
   ["Rake up and destroy fallen leaves in autumn (the fungus overwinters there).", "Prune for open canopy so leaves dry quickly.", "Prefer scab-resistant varieties.", "Protectant fungicide programme from green tip as advised by your local agriculture office."]),
 "Apple|Black rot": ("Fungal disease (Botryosphaeria). Leaf 'frog-eye' spots, rotting fruit and cankers on branches.",
   ["Prune out cankers and dead wood and burn or bury it.", "Remove mummified fruit from tree and ground.", "Keep trees from drought stress.", "Use registered fungicides only as advised locally."]),
 "Apple|Cedar apple rust": ("Fungal disease needing both apple and juniper/cedar. Yellow-orange leaf spots.",
   ["Remove nearby juniper/cedar galls if practical.", "Plant resistant apple varieties.", "Protectant fungicide from pink bud to petal fall if advised locally."]),
 "Cherry (including sour)|Powdery mildew": ("Fungal disease. White powdery coating on young leaves and shoots.",
   ["Prune for airflow and remove infected shoots.", "Avoid excess nitrogen fertiliser.", "Sulfur or other registered fungicide at first signs, per label."]),
 "Corn (maize)|Cercospora leaf spot Gray leaf spot": ("Fungal disease. Narrow rectangular tan-grey lesions between leaf veins; favoured by warm, humid weather and maize residue.",
   ["Rotate away from maize for at least a year and manage crop residue.", "Choose tolerant hybrids next season.", "Avoid dense planting that keeps leaves wet.", "Consider a foliar fungicide only if lesions reach the upper leaves before tasselling - check thresholds with your local agriculture office."]),
 "Corn (maize)|Common rust": ("Fungal disease (Puccinia sorghi). Small reddish-brown powdery pustules on both leaf surfaces.",
   ["Usually minor; monitor how many leaves are affected.", "Use resistant hybrids in future.", "Fungicide only for severe early infection on susceptible hybrids, as advised locally."]),
 "Corn (maize)|Northern Leaf Blight": ("Fungal disease (Exserohilum). Long cigar-shaped grey-green to tan lesions, 2-15 cm.",
   ["Rotate crops and bury or break down residue.", "Plant resistant hybrids.", "If lesions are on or above the ear leaf before silking, ask your local agriculture office about fungicide timing."]),
 "Grape|Black rot": ("Fungal disease (Guignardia). Brown leaf spots with dark borders and shrivelled black berries.",
   ["Remove mummified berries and infected canes.", "Open the canopy for airflow and sunlight.", "Protective fungicide from early shoot growth through fruit set, as advised locally."]),
 "Grape|Esca (Black Measles)": ("Wood-rot disease complex. Tiger-stripe leaves and spotted berries; no cure.",
   ["Mark affected vines and remove badly affected wood in dry weather.", "Protect pruning wounds and avoid large cuts.", "Reduce vine stress (water, nutrition).", "Ask your local agriculture office about severity and replanting."]),
 "Grape|Leaf blight (Isariopsis Leaf Spot)": ("Fungal leaf spot. Dark irregular spots, leaves may drop early.",
   ["Remove and destroy fallen infected leaves.", "Improve airflow by pruning.", "Use registered fungicides only as advised locally."]),
 "Orange|Haunglongbing (Citrus greening)": ("Serious bacterial disease spread by the Asian citrus psyllid. Blotchy yellow leaves, lopsided bitter fruit. No cure.",
   ["Report to your local agriculture or horticulture office quickly.", "Remove infected trees as advised to protect neighbouring trees.", "Control psyllids and use certified disease-free nursery plants."]),
 "Peach|Bacterial spot": ("Bacterial disease (Xanthomonas). Small angular leaf spots, shot-holes and spotted fruit.",
   ["Plant tolerant varieties.", "Avoid overhead irrigation and heavy nitrogen.", "Copper-based sprays in dormancy/early season as per label and local advice."]),
 "Pepper, bell|Bacterial spot": ("Bacterial disease (Xanthomonas). Dark water-soaked leaf spots and rough fruit spots; spreads in wet, warm weather.",
   ["Use certified disease-free seed and rotate beds for 2-3 years.", "Do not handle plants when wet.", "Remove and destroy badly infected plants and debris.", "Copper-based sprays per label may slow spread."]),
 "Potato|Early blight": ("Fungal disease (Alternaria). Dark concentric 'target' spots on older leaves.",
   ["Rotate crops and remove plant debris.", "Keep plants well fed and watered (stressed plants are hit harder).", "Protectant fungicide if spreading, as advised locally."]),
 "Potato|Late blight": ("Serious disease (Phytophthora infestans). Water-soaked dark blotches, white mould underneath in humid weather; can destroy a crop within days.",
   ["Act fast: remove and destroy infected plants, do not compost them.", "Destroy cull piles and volunteer potatoes.", "Use certified seed and avoid overhead irrigation.", "Ask your local agriculture office about protective and curative fungicides now."]),
 "Squash|Powdery mildew": ("Fungal disease. White powder on leaf surfaces; leaves yellow and die early.",
   ["Space plants and trim crowding leaves for airflow.", "Water at the base, in the morning.", "Sulfur, potassium bicarbonate or other registered products at first signs, per label."]),
 "Strawberry|Leaf scorch": ("Fungal disease (Diplocarpon). Small purple spots that merge, leaf edges look scorched.",
   ["Remove infected leaves after harvest and renovate beds.", "Avoid overhead irrigation and overcrowding.", "Plant resistant varieties."]),
 "Tomato|Bacterial spot": ("Bacterial disease (Xanthomonas). Small dark greasy leaf spots and rough fruit spots.",
   ["Use certified seed/transplants and rotate 2-3 years.", "Avoid working among wet plants.", "Copper-based sprays per label can reduce spread; remove severely infected plants."]),
 "Tomato|Early blight": ("Fungal disease (Alternaria). Brown spots with concentric rings on lower leaves first.",
   ["Remove lower infected leaves and mulch soil to stop splash.", "Stake plants and water at the base.", "Rotate crops; protectant fungicide if it keeps spreading, as advised locally."]),
 "Tomato|Late blight": ("Serious disease (Phytophthora infestans). Large greasy grey-brown blotches, white mould underneath in cool wet weather.",
   ["Remove and destroy infected plants quickly (do not compost).", "Keep foliage dry; avoid overhead watering.", "Ask your local agriculture office about protective fungicide timing."]),
 "Tomato|Leaf Mold": ("Fungal disease (Passalora). Yellow patches on top of leaves with olive-grey mould underneath; common in humid greenhouses.",
   ["Lower humidity and increase ventilation.", "Remove infected leaves and avoid wetting foliage.", "Use resistant varieties."]),
 "Tomato|Septoria leaf spot": ("Fungal disease. Many small round spots with grey centres and dark edges on lower leaves.",
   ["Remove infected lower leaves and mulch.", "Rotate crops and clean up debris.", "Protectant fungicide if spreading, as advised locally."]),
 "Tomato|Spider mites Two-spotted spider mite": ("Tiny sap-sucking mites. Fine stippling, bronzing and webbing, worst in hot dry weather.",
   ["Rinse leaf undersides with a strong water spray.", "Insecticidal soap or horticultural oil per label.", "Avoid broad-spectrum insecticides that kill natural predators.", "Keep plants watered and reduce dust."]),
 "Tomato|Target Spot": ("Fungal disease (Corynespora). Brown spots with rings on leaves, stems and fruit.",
   ["Improve airflow and avoid wet foliage.", "Remove infected leaves and clean up debris.", "Protectant fungicide if needed, as advised locally."]),
 "Tomato|Tomato mosaic virus": ("Viral disease spread by contact and seed. Mottled light/dark green leaves, distorted growth. No cure.",
   ["Remove and destroy infected plants.", "Wash hands and disinfect tools between plants.", "Use certified virus-free seed and resistant varieties."]),
 "Tomato|Tomato Yellow Leaf Curl Virus": ("Viral disease spread by whiteflies. Small yellow curled leaves, stunted plants. No cure.",
   ["Remove infected plants early.", "Control whiteflies (nets in nurseries, yellow sticky traps, reflective mulch).", "Plant resistant/tolerant varieties."]),
}
FOOTER = "Confirm with your local agriculture office (for example the KVK) before spraying anything, and follow the product label."


def advice_for(crop, disease, healthy):
    if healthy:
        return ("No sign of disease found on this leaf.", ["Keep monitoring, water and feed normally.", "Scan again if you see spots, curling or mould."])
    return ADVICE.get(f"{crop}|{disease}", ("A disease class was detected.", ["Ask your local agriculture office to confirm."]))


# ------------------------------------------------------------------ model wrapper
class TorchBackend:
    def __init__(self, path):
        import torch, timm
        self.torch = torch
        meta, sd = read_checkpoint(path)
        self.meta = meta
        n = int(meta["num_classes"])
        self.classes = [meta["class_mapping"][i] for i in range(n)]
        self.model = timm.create_model(meta["model_name"], pretrained=False, num_classes=n)
        res = self.model.load_state_dict({k: torch.from_numpy(np.array(v)) for k, v in sd.items()}, strict=True)
        self.model.eval()
        self.lock = threading.Lock()

    def probs(self, x):                                            # x: float32 numpy (1,3,H,W)
        with self.lock, self.torch.inference_mode():
            logits = self.model(self.torch.from_numpy(x))
            return self.torch.softmax(logits, dim=1)[0].numpy()


_backend = None
_load_error = None
_load_lock = threading.Lock()


def set_backend(b):                                                # used by tests
    global _backend, _load_error
    _backend, _load_error = b, None


def load():
    global _backend, _load_error
    with _load_lock:
        if _backend is not None: return _backend
        try:
            _backend = TorchBackend(MODEL_PATH); _load_error = None
        except Exception as e:
            _load_error = f"{type(e).__name__}: {e}"
        return _backend


def status():
    b = _backend
    return {"loaded": b is not None, "error": _load_error, "model_path": MODEL_PATH,
            "model_name": getattr(b, "meta", {}).get("model_name") if b else None,
            "val_accuracy": getattr(b, "meta", {}).get("best_val_accuracy") if b else None,
            "classes": len(b.classes) if b else None, "img_size": IMG_SIZE}


def preprocess(img_bytes):
    from PIL import Image, ImageOps
    img = Image.open(io.BytesIO(img_bytes)); img.load()
    img = ImageOps.exif_transpose(img).convert("RGB")
    thumb = img.copy(); thumb.thumbnail((640, 640))
    arr = np.asarray(img.resize((IMG_SIZE, IMG_SIZE), Image.BICUBIC), dtype=np.float32) / 255.0
    arr = (arr - np.array(MEAN, dtype=np.float32)) / np.array(STD, dtype=np.float32)
    return arr.transpose(2, 0, 1)[None].astype(np.float32), thumb


def predict(img_bytes, active_crop=None):
    """Returns a result dict. Raises RuntimeError with a readable message if the model is not available."""
    b = _backend or load()
    if b is None:
        raise RuntimeError("Disease model not available: " + (_load_error or "unknown error") +
                           "  (install:  pip install torch torchvision timm pillow  and put the model in server/models/)")
    x, thumb = preprocess(img_bytes)
    p = b.probs(x)
    order = np.argsort(-p)[:3]
    top = []
    for i in order:
        crop, disease = pretty(b.classes[int(i)])
        top.append({"label": b.classes[int(i)], "crop": crop, "disease": disease, "healthy": disease.lower() == "healthy", "conf": float(p[int(i)])})
    best = top[0]
    about, actions = advice_for(best["crop"], best["disease"], best["healthy"])
    warnings = []
    if best["conf"] < CONF_MIN:
        status_ = "not_confident"
        warnings.append("The model is not confident. Take a closer, sharper photo of one leaf in daylight against a plain background.")
    else:
        status_ = "healthy" if best["healthy"] else "disease"
    if active_crop:
        want = CROP_MAP.get(active_crop)
        if want is None:
            warnings.append(f"Your active crop ({active_crop}) is not one of the plants this model was trained on, so treat this result as unreliable.")
        elif want != best["crop"]:
            warnings.append(f"The photo looks like {best['crop']}, but your active crop is {active_crop}. Check the photo or the active crop.")
    return {"status": status_, "best": best, "top": top, "about": about, "actions": actions, "warnings": warnings, "footer": FOOTER}, thumb


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("usage: python disease.py leaf.jpg"); sys.exit(1)
    print("loading model...")
    if load() is None: sys.exit("FAILED: " + str(_load_error))
    res, _ = predict(open(sys.argv[1], "rb").read())
    print(json.dumps(res, indent=2))
