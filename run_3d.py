import os
os.environ['DUALNODE_OFFSCREEN'] = '1'  # força offscreen
os.environ['DISPLAY'] = ':99'           # display virtual se precisar

import main
main.main()
