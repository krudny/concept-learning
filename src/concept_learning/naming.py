from PIL import Image

from concept_learning.llm import generate_json

SYSTEM_PROMPT = "You are an expert in ornithology."
SCHEMA = {"type": "object", "properties": {"concept_name": {"type": "string"}}, "required": ["concept_name"]}

PROMPT_BEFORE_IMAGES = (
    "We're studying a neuron in a neural network. The neuron responds to a specific visual concept.\n"
    "You will be shown a series of images with their corresponding activation value for that neuron.\n"
    "The highly activating regions are highlighted. The rest of the image is intentionally darkened.\n"
    "Your task is to identify the common visual concept in the highlighted regions of the high-activation images that is absent from the zero-activation images.\n"
    "This concept should be present in every image with positive activation but not in those with zero activation.\n"
)

PROMPT_AFTER_IMAGES = (
    "Now that you've analyzed the images, provide just a concept name, phrased as concisely as possible while keeping necessary distinguishing details.\n"
    "Name the visual attribute or combination of attributes that clearly appears to cause the activation, rather than describing the full images or including weak or incidental correlations. Avoid vague names like 'distinctive pattern'.\n"
    "Return a JSON object with one key, concept_name.\n"
    "Consider that the neuron mostly activates with images of the following classes: {classes}. "
    "The concept name must not be equal to any of these classes.\n"
    "The darkening is only a visualization aid, so do not treat its shape as part of the concept or darkened content as evidence for activation.\n"
    "Use the bright regions in high-activation images to identify the concept, and use the zero-activation images to test whether that same concept is selective.\n"
)

LEAK_RETRY = "Your previous answer, '{name}', contains a bird species name. Name a visual attribute of the bird instead."


def neuron_images(explorer, neuron, config):
    top, values = explorer.top_images(neuron, config["naming_n_active"])
    inactive = explorer.inactive_images(neuron, config["naming_n_inactive"])
    load = lambda indices: [explorer.dataset.load_image_by_name(explorer.image_names[i]) for i in indices]
    images = explorer.masked_images(load(top), neuron) + [explorer._display(image) for image in load(inactive)]
    return images, values + [0.0] * len(inactive)


def image_grid(images, columns=5, size=224):
    rows = -(-len(images) // columns)
    grid = Image.new("RGB", (columns * size, rows * size))
    for i, image in enumerate(images):
        grid.paste(image.resize((size, size)), ((i % columns) * size, (i // columns) * size))
    return grid


def name_neuron(explorer, neuron, config):
    images, values = neuron_images(explorer, neuron, config)
    top_classes = [name for name, _ in explorer.class_counts(neuron, 50).most_common(config["naming_top_classes"])]

    parts = [PROMPT_BEFORE_IMAGES]
    for i, (image, value) in enumerate(zip(images, values), start=1):
        parts += [f"Image {i}, activation {value:.2f}", image]
    parts.append(PROMPT_AFTER_IMAGES.format(classes=", ".join(top_classes)))

    bird_groups = {c.lower().split()[-1] for c in explorer.class_names}
    leaks = lambda name: bool(bird_groups & set(name.replace("-", " ").split()))
    name = generate_json(parts, SCHEMA, SYSTEM_PROMPT, config)["concept_name"].lower().strip()
    if leaks(name):
        name = generate_json(parts + [LEAK_RETRY.format(name=name)], SCHEMA, SYSTEM_PROMPT, config)["concept_name"].lower().strip()

    return {
        "neuron": neuron,
        "concept_name": name,
        "class_leak": leaks(name),
        "n_active_images": int(explorer.neuron_counts[neuron]),
        "top_classes": "; ".join(top_classes),
    }, image_grid(images)
