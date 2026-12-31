"""Exclusive phase accounting: fresh work and cache hits must never be mixed."""
PHASES = ('image_preparation_seconds', 'paddle_request_seconds',
          'tesseract_recognition_seconds', 'tesseract_layout_seconds',
          'layout_other_seconds', 'ocr_checks_seconds', 'other_ocr_seconds',
          'document_other_seconds', 'field_extraction_seconds', 'worker_other_seconds',
          'cache_access_seconds')


def cache_phases(observations, layout_seconds, layout_tesseract_seconds, elapsed):
    phases = {name: 0.0 for name in PHASES}
    for observation in observations:
        if observation.get('selected_base'):
            for name, seconds in observation.get('quality', {}).get('phase_timings', {}).items():
                if name in phases:
                    phases[name] += float(seconds)
    phases['tesseract_layout_seconds'] = layout_tesseract_seconds
    phases['layout_other_seconds'] = max(0.0, layout_seconds - layout_tesseract_seconds)
    phases['document_other_seconds'] = max(0.0, elapsed - sum(phases.values()))
    return phases


def receipt_phases(metadata, cache_hit, cache_access_seconds, field_seconds):
    phases = {name: 0.0 for name in PHASES}
    if cache_hit:
        phases['cache_access_seconds'] = cache_access_seconds
    else:
        phases.update({name: float(value) for name, value in metadata.get('phase_timings', {}).items()
                       if name in phases})
        phases['cache_access_seconds'] = max(0.0, cache_access_seconds - sum(phases.values()))
    phases['field_extraction_seconds'] = field_seconds
    return phases


def finish(phases, elapsed):
    result = {name: float(phases.get(name, 0.0)) for name in PHASES}
    result['worker_other_seconds'] += max(0.0, elapsed - sum(result.values()))
    return result
