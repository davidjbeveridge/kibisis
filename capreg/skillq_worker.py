"""Read-only metadata extraction through the existing Skillq catalog API."""
import importlib.util
import json
import sys


def main():
    source,config=sys.argv[1:]
    spec=importlib.util.spec_from_file_location('skillq_native',source)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    entries,errors=module.catalog(json.load(open(config)))
    if errors:raise ValueError('Skillq reported catalog errors')
    print(json.dumps([{'id':e['id'],'availability':'available'} for e in entries]))

if __name__=='__main__':
    try:main()
    except Exception:
        print('Skillq metadata unavailable',file=sys.stderr);sys.exit(2)
